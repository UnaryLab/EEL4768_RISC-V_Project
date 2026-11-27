#!/usr/bin/env python3
"""Phase 9 synthesis flow. Runs inside the course Docker image; students start
it with scripts/synth_report.sh, not directly.

    python3 run_flow.py --design DIR --out DIR [--jobs N] [--keep-vcd]

Steps
  1. Collect the design's .v files (hart_tb.v and main_memory.v are supplied
     by the flow and skipped) and check the cache rule (elab.tcl): the cache
     (module cache and everything under it) declares no memory arrays; its
     storage is outside the design, reached through hart ports
     i_sram_<name> / o_sram_<name>_we / _waddr / _wdata. The testbench
     supplies that storage (generated sram_decl.vh / sram_ports.vh).
  2. RTL simulation of the three programs in ../programs/ (iverilog). Each
     retire trace must match the expected trace (same rules as Phase 7's
     grader).
  3. Synthesis to the sky130_fd_sc_hd cell library (Yosys, synth.tcl).
  4. Gate-level simulation of the netlist on the same programs (iverilog with
     the cell models). The retire trace must match the RTL run, so the
     netlist is known to be the same design. Each run's switching activity
     (VCD) goes to OpenROAD for dynamic power (analyze.tcl). One more
     OpenROAD run without activity gives area and leakage.
  5. Write synthesis_report.log: a readable summary plus a sealed record
     that the grader checks.

Performance (cycles, IPC) comes from the gate-level runs. The cache is
synthesized and simulated at the fixed setting CACHE_PARAMS below. The
16 KB Phase 7 default is far too large to synthesize on a laptop, even with
the storage outside: reading any of 128 lines is about 500k gates.
"""

from __future__ import annotations

import argparse
import base64
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FLOW_VERSION = "phase9-flow-2"
FLOW_DIR = Path(__file__).resolve().parent
PROGRAMS_DIR = FLOW_DIR.parent / "programs"
PROGRAMS = ("program_1", "program_2", "program_3")

PDK_CELLS = Path(os.environ.get("PDK_ROOT", "/foss/pdks")) / "sky130A/libs.ref/sky130_fd_sc_hd"
LIBERTY = PDK_CELLS / "lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
CELL_MODELS = PDK_CELLS / "verilog"

CLK_PERIOD_NS = 20                       # 50 MHz
# hart parameters fixed for synthesis and both simulations. RESET_ADDR and
# BLOCK_SIZE match the Phase 7 testbench; the cache is 1 KB direct-mapped.
CACHE_PARAMS = {"CACHE_SIZE": 1, "NUM_WAYS": 1, "EVICT_POLICY": 0, "PREFETCH_EN": 0}
HART_PARAMS = {"RESET_ADDR": 0x00400000, "BLOCK_SIZE": 128, **CACHE_PARAMS}

FLOW_SUPPLIED = {"hart_tb.v", "main_memory.v"}
# Cache storage kept outside the design: for each array <name>, hart has the
# ports i_sram_<name> (every entry, entry k at bits [k*W +: W]) and
# o_sram_<name>_we / o_sram_<name>_waddr / o_sram_<name>_wdata (one write).
SRAM_WE_RE = re.compile(r"^o_sram_(\w+)_we$")
MAX_MISMATCHES = 5

_W = [0x1b0d490d, 0x2b56e287, 0x37892aac, 0xa98de625,
      0x74707ca5, 0x7ca95e81, 0xaa46b77e, 0x121c04aa]


class FlowError(Exception):
    """A problem with the design: message for the student, then exit 1."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def log(msg=""):
    print(msg, flush=True)


def run(args, cwd, timeout, env=None, stdout_path=None):
    """Run a tool; returns (returncode, stdout, stderr)."""
    full_env = {**os.environ, **(env or {})}
    out = open(stdout_path, "w") if stdout_path else subprocess.PIPE
    try:
        p = subprocess.run(args, cwd=cwd, env=full_env, stdout=out, stderr=subprocess.PIPE,
                           text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return -9, "", f"timed out after {timeout} s"
    finally:
        if stdout_path:
            out.close()
    stdout = Path(stdout_path).read_text(errors="replace") if stdout_path else p.stdout
    return p.returncode, stdout, p.stderr


def host_paths(text, out: Path):
    """Container paths under the output folder -> the student's own paths."""
    host = os.environ.get("PHASE9_HOST_OUT")
    return text.replace(str(out), host) if host else text


def tail(text, n=25):
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return "\n".join("    " + ln for ln in lines[-n:])


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tool_version(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=30)
        return (p.stdout or p.stderr).strip().splitlines()[0].strip()
    except Exception:  # noqa: BLE001 - informational only
        return "unknown"


# ---------------------------------------------------------------------------
# Retire-trace comparison (same contract as Phase 7's grader)
# ---------------------------------------------------------------------------

TRACE_LINE_RE = re.compile(
    r"^\[([0-9a-fA-FxX]{8})\] ([0-9a-fA-FxX]{8}) "
    r"r\[\s*(\d+|--)\]=([0-9a-fA-FxX]{8}|--------) r\[\s*(\d+|--)\]=([0-9a-fA-FxX]{8}|--------)"
    r"(?: w\[\s*(\d+)\]=([0-9a-fA-FxX]{8}))?"
    r"(?: ([ls])\[([0-9a-fA-FxX]{8}),([01xX]{4})\]=([0-9a-fA-FxX]{8}))?"
    r"( TRAP)?$")
HALTED_RE = re.compile(r"^Program halted after (\d+) cycles\.", re.M)
NOT_HALTED_RE = re.compile(r"^Program did not halt", re.M)
RETIRED_RE = re.compile(r"^Total instructions retired: (\d+)", re.M)
X_RETIRE_RE = re.compile(r"^ERROR: o_retire_valid is .*$", re.M)


def _hex(s):
    try:
        return int(s, 16)
    except ValueError:
        return s          # contains x: never equal to a clean value


class Retire:
    def __init__(self, line):
        m = TRACE_LINE_RE.match(line)
        self.line = line
        self.ok = m is not None
        if not m:
            return
        g = m.groups()
        self.pc, self.inst = _hex(g[0]), _hex(g[1])
        self.rs1 = None if g[2] == "--" else (int(g[2]), _hex(g[3]))
        self.rs2 = None if g[4] == "--" else (int(g[4]), _hex(g[5]))
        self.rd = (int(g[6]), _hex(g[7])) if g[6] is not None else (0, 0)
        self.mem_op = g[8]
        self.mem = (_hex(g[9]), g[10], _hex(g[11])) if g[8] else None
        self.trap = g[12] is not None


def masked_equal(mask, a, b):
    if not isinstance(a, int) or not isinstance(b, int) or "x" in mask.lower():
        return False
    return all(((a >> (8 * i)) & 0xFF) == ((b >> (8 * i)) & 0xFF)
               for i in range(4) if mask[3 - i] == "1")


def retire_differs(got, exp):
    """None if `got` matches `exp` on the retire contract, else a reason."""
    if not got.ok:
        return f"unreadable retire line: {got.line}"
    if got.pc != exp.pc:
        return "pc"
    if got.inst != exp.inst:
        return "instruction"
    if got.trap != exp.trap:
        return "trap"
    if exp.rs1 is not None and got.rs1 != exp.rs1:
        return "rs1"
    if exp.rs2 is not None and got.rs2 != exp.rs2:
        return "rs2"
    if got.rd != exp.rd:
        return "rd write"
    if got.mem_op != exp.mem_op:
        return "memory operation"
    if exp.mem_op:
        if got.mem[0] != exp.mem[0] or got.mem[1] != exp.mem[1]:
            return "memory address/mask"
        if exp.mem_op == "s" and not masked_equal(exp.mem[1], got.mem[2], exp.mem[2]):
            return "store data"
    return None


def parse_run(stdout):
    """-> dict(retires, cycles, retired, problem)."""
    res = {"retires": [Retire(ln) for ln in stdout.splitlines() if ln.startswith("[")],
           "cycles": None, "retired": None, "problem": None}
    xm = X_RETIRE_RE.search(stdout)
    if xm:
        res["problem"] = xm.group(0)[len("ERROR: "):]
    elif NOT_HALTED_RE.search(stdout) or not HALTED_RE.search(stdout):
        res["problem"] = "did not halt (no ebreak retired within the cycle limit)"
    else:
        res["cycles"] = int(HALTED_RE.search(stdout).group(1))
        res["retired"] = int(RETIRED_RE.search(stdout).group(1))
    return res


def compare(got_lines, exp_lines, got_name, exp_name):
    """List of mismatch descriptions (empty = same)."""
    msgs = []
    for i in range(max(len(got_lines), len(exp_lines))):
        g = got_lines[i] if i < len(got_lines) else None
        e = exp_lines[i] if i < len(exp_lines) else None
        if g is None or e is None or retire_differs(g, e):
            why = ("nothing retired" if g is None else "extra instruction retired" if e is None
                   else retire_differs(g, e))
            msgs.append(f"  retire #{i + 1} ({why})\n"
                        f"    {exp_name:9s}: {e.line if e else '(halted already)'}\n"
                        f"    {got_name:9s}: {g.line if g else '(nothing)'}")
            if len(msgs) >= MAX_MISMATCHES:
                break
    return msgs


# ---------------------------------------------------------------------------
# Flow steps
# ---------------------------------------------------------------------------

def collect_design(design_dir: Path):
    files = sorted(p for p in design_dir.rglob("*.v")
                   if p.is_file() and p.name not in FLOW_SUPPLIED
                   and not any(part.startswith(".") for part in p.relative_to(design_dir).parts))
    if not files:
        raise FlowError(f"No .v files found in your design folder ({design_dir}).")
    if not any(re.search(r"^\s*module\s+hart\b", f.read_text(errors="replace"), re.M) for f in files):
        raise FlowError("No 'module hart' found in your design files. The top module must be named hart.")
    return files


def strip_comments(text):
    """Comments and strings become spaces (newlines kept, so line numbers stay)."""
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"',
                  lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)


def _skip_dims(s, i):
    """Index just after the [...] dimensions (any number, nested) starting at s[i]."""
    while True:
        j = i
        while j < len(s) and s[j].isspace():
            j += 1
        if j >= len(s) or s[j] != "[":
            return i
        depth = 0
        while j < len(s):
            depth += {"[": 1, "]": -1}.get(s[j], 0)
            j += 1
            if depth == 0:
                break
        i = j


DECL_RE = re.compile(r"\b(?:reg|logic|integer)\b")
PORT_KW_RE = re.compile(r"\s*(?:input|output|inout)\b")
MODULE_RE = re.compile(r"\bmodule\s+([A-Za-z_]\w*)(.*?)\bendmodule\b", re.S)


def memory_objects(body):
    """(offset, name) of each memory array (reg/logic/integer with an unpacked
    dimension after the name, e.g. reg [7:0] mem [0:15]) declared in `body`,
    which must be free of comments."""
    found = []
    for m in DECL_RE.finditer(body):
        i = m.end()
        sm = re.match(r"\s*(?:signed|unsigned)\b", body[i:])
        if sm:
            i += sm.end()
        i = _skip_dims(body, i)                      # packed dimensions
        depth, start, j = 0, i, i
        while j <= len(body):
            c = body[j] if j < len(body) else ";"
            if c in "([{":
                depth += 1
            elif c in ")]}" and depth > 0:
                depth -= 1
            elif depth == 0 and c in ",;)":
                item = body[start:j]
                if PORT_KW_RE.match(item):           # next port of an ANSI port list
                    break
                nm = re.match(r"\s*([A-Za-z_]\w*)\s*\[", item)
                if nm:
                    found.append((start + nm.start(1), nm.group(1)))
                if c != ",":
                    break
                start = j + 1
            j += 1
    return found


def source_module(yosys_name):
    """Yosys module name -> the module name in the source ($paramod...\\cache... -> cache)."""
    m = re.match(r"^\$paramod(?:\$[0-9a-f]+)?\\([^\\]+)", yosys_name)
    return m.group(1) if m else yosys_name.lstrip("\\")


def parse_ports(path: Path):
    """RTLIL wire dump -> {port name: (direction, width)}."""
    ports = {}
    for ln in path.read_text().splitlines():
        t = ln.split()
        if not t or t[0] != "wire":
            continue
        width = int(t[t.index("width") + 1]) if "width" in t else 1
        direction = next((d for d in ("input", "output", "inout") if d in t), None)
        ports[t[-1].lstrip("\\")] = (direction, width)
    return ports


def storage_arrays(ports):
    """-> ({name: {entries, width, addr_bits}}, [problems])"""
    arrays, problems, used = {}, [], set()
    for n in sorted(SRAM_WE_RE.match(p).group(1) for p in ports if SRAM_WE_RE.match(p)):
        want = {f"i_sram_{n}": "input", f"o_sram_{n}_we": "output",
                f"o_sram_{n}_waddr": "output", f"o_sram_{n}_wdata": "output"}
        used.update(want)
        bad = [f"{p} ({d})" for p, d in want.items() if ports.get(p, (None, 0))[0] != d]
        if bad:
            problems.append(f"array '{n}': missing or wrong direction: " + ", ".join(bad))
            continue
        width = ports[f"o_sram_{n}_wdata"][1]
        total = ports[f"i_sram_{n}"][1]
        abits = ports[f"o_sram_{n}_waddr"][1]
        if ports[f"o_sram_{n}_we"][1] != 1:
            problems.append(f"array '{n}': o_sram_{n}_we must be 1 bit")
        elif total % width:
            problems.append(f"array '{n}': i_sram_{n} is {total} bits, not a whole number of "
                            f"{width}-bit entries (the width of o_sram_{n}_wdata)")
        elif (1 << abits) < total // width:
            problems.append(f"array '{n}': o_sram_{n}_waddr ({abits} bits) cannot address all "
                            f"{total // width} entries")
        else:
            arrays[n] = {"entries": total // width, "width": width, "addr_bits": abits}
    stray = sorted(p for p in ports if re.match(r"^[io]_sram_", p) and p not in used)
    if stray:
        problems.append("ports that are not part of a complete array: " + ", ".join(stray))
    return arrays, problems


STORAGE_HELP = ("  See \"Cache storage\" in documentation/README.md for the rule and an example.")


def check_step(files, design_dir: Path, work: Path):
    """Elaborate the design, check the cache rule and find the storage arrays.
    Writes the testbench include files; returns the arrays."""
    d = work / "check"
    d.mkdir()
    (d / "rtl_files.txt").write_text("\n".join(map(str, files)) + "\n")
    params = " ".join(f"{k} {v}" for k, v in HART_PARAMS.items())
    rc, out, err = run(["yosys", "-q", "-l", "yosys.log", "-c", str(FLOW_DIR / "elab.tcl")], cwd=d,
                       timeout=1800, env={"RTL_LIST": str(d / "rtl_files.txt"), "PARAMS": params})
    if rc != 0:
        ylog = (d / "yosys.log").read_text(errors="replace") if (d / "yosys.log").exists() else ""
        errs = [ln for ln in ylog.splitlines() if "ERROR" in ln]
        raise FlowError("Yosys could not read your design:\n" + tail("\n".join(errs) or err or ylog, 15)
                        + f"\n  Full log: {d / 'yosys.log'}")

    cache_mods = {source_module(n) for n in (d / "cache_modules.txt").read_text().split()}
    if not cache_mods:
        raise FlowError("No module named cache is used under hart. Keep the name cache for your\n"
                        "  Phase 5 data cache module: the flow checks the cache by that name.")
    found = []
    for f in files:
        text = f.read_text(errors="replace")
        clean, lines = strip_comments(text), text.splitlines()
        for m in MODULE_RE.finditer(clean):
            if m.group(1) in cache_mods:
                for off, _ in memory_objects(m.group(2)):
                    ln = clean.count("\n", 0, m.start(2) + off) + 1
                    found.append(f"{f.relative_to(design_dir)}:{ln}: {lines[ln - 1].strip()}")
    if found:
        raise FlowError(
            "Your cache declares memory arrays. For synthesis, the cache's storage (tags,\n"
            "  valid and dirty bits, data, ...) must be outside the design, like the SRAM of a\n"
            "  real chip: move each array out to ports of hart (i_sram_<name>,\n"
            "  o_sram_<name>_we, o_sram_<name>_waddr, o_sram_<name>_wdata). Found in "
            + ", ".join(sorted(cache_mods)) + ":\n"
            + "\n".join("    " + x for x in found[:20]) + ("\n    ..." if len(found) > 20 else "")
            + "\n" + STORAGE_HELP)

    ports = parse_ports(d / "ports.txt")
    arrays, problems = storage_arrays(ports)
    if problems:
        raise FlowError("The cache storage ports of hart are not right:\n"
                        + "\n".join("    " + x for x in problems) + "\n" + STORAGE_HELP)
    if not arrays:
        raise FlowError("hart has no cache storage ports (i_sram_<name>, o_sram_<name>_we,\n"
                        "  o_sram_<name>_waddr, o_sram_<name>_wdata). The cache's storage must be\n"
                        "  outside the design.\n" + STORAGE_HELP)
    bits = sum(a["entries"] * a["width"] for a in arrays.values())
    need = HART_PARAMS["CACHE_SIZE"] * 1024 * 8
    if bits < need:
        raise FlowError(f"The cache storage ports hold {bits:,} bits, but a {HART_PARAMS['CACHE_SIZE']} KB "
                        f"cache has {need:,} bits of\n"
                        "  data alone. All of the cache's storage must be outside the design.\n" + STORAGE_HELP)
    write_tb_includes(arrays, work / "tb")
    # Optional hart ports: i_mem_ready was dropped from Phase 7's hart
    # (2026-11-24); connect it only when the design still has it.
    optional = ["        .i_mem_ready(i_mem_ready),"] if ports.get("i_mem_ready", (None,))[0] == "input" else []
    (work / "tb" / "optional_ports.vh").write_text("\n".join(optional) + "\n")
    return arrays


def write_tb_includes(arrays, d: Path):
    """sram_decl.vh (the storage) and sram_ports.vh (its hart connections),
    included by flow_tb.v."""
    d.mkdir()
    decl = ["// Generated by run_flow.py: the cache storage that the design keeps outside.",
            "// Every entry is 0 at the start and while i_rst is 1. The write port's",
            "// values of a cycle (sampled 1 ns after the falling edge, when they have",
            "// settled) are written at the rising edge that ends the cycle.", ""]
    conn = []
    for n, a in arrays.items():
        e, w, ab, p = a["entries"], a["width"], a["addr_bits"], f"sram_{n}"
        decl += [
            f"// {n}: {e} entries x {w} bits",
            f"reg  [{w - 1}:0] {p}_mem [0:{e - 1}];",
            f"wire [{e * w - 1}:0] {p}_all;",
            f"wire {p}_we;",
            f"wire [{ab - 1}:0] {p}_waddr;",
            f"wire [{w - 1}:0] {p}_wdata;",
            f"reg  {p}_we_q = 1'b0;",
            f"reg  [{ab - 1}:0] {p}_waddr_q;",
            f"reg  [{w - 1}:0] {p}_wdata_q;",
            f"integer {p}_k;",
            f"genvar {p}_g;",
            f"generate for ({p}_g = 0; {p}_g < {e}; {p}_g = {p}_g + 1) begin : {p}_entry",
            f"    assign {p}_all[{p}_g*{w} +: {w}] = {p}_mem[{p}_g];",
            "end endgenerate",
            f"initial for ({p}_k = 0; {p}_k < {e}; {p}_k = {p}_k + 1) {p}_mem[{p}_k] = {w}'b0;",
            "always @(negedge i_clk) begin",
            "    #1;",
            f"    {p}_we_q    <= ({p}_we === 1'b1);",
            f"    {p}_waddr_q <= {p}_waddr;",
            f"    {p}_wdata_q <= {p}_wdata;",
            "end",
            "always @(posedge i_clk)",
            "    if (i_rst)",
            f"        for ({p}_k = 0; {p}_k < {e}; {p}_k = {p}_k + 1) {p}_mem[{p}_k] <= {w}'b0;",
            f"    else if ({p}_we_q && {p}_waddr_q < {e})",
            f"        {p}_mem[{p}_waddr_q] <= {p}_wdata_q;",
            ""]
        conn += [f"        .i_sram_{n}({p}_all),", f"        .o_sram_{n}_we({p}_we),",
                 f"        .o_sram_{n}_waddr({p}_waddr),", f"        .o_sram_{n}_wdata({p}_wdata),"]
    (d / "sram_decl.vh").write_text("\n".join(decl) + "\n")
    (d / "sram_ports.vh").write_text("\n".join(conn) + "\n")


def defines():
    return [f"-DCLK_PERIOD_NS={CLK_PERIOD_NS}", f"-DCACHE_KB={CACHE_PARAMS['CACHE_SIZE']}",
            f"-DCACHE_WAYS={CACHE_PARAMS['NUM_WAYS']}", f"-DCACHE_POLICY={CACHE_PARAMS['EVICT_POLICY']}"]


def rtl_step(files, work: Path):
    sim = work / "rtl" / "rtl.vvp"
    sim.parent.mkdir(parents=True)
    rc, out, err = run(["iverilog", *defines(), "-I", str(work / "tb"), "-s", "hart_tb", "-o", str(sim),
                        *map(str, files),
                        str(FLOW_DIR / "main_memory.v"), str(FLOW_DIR / "flow_tb.v")],
                       cwd=sim.parent, timeout=300)
    if rc != 0:
        raise FlowError("Your design does not compile with iverilog (RTL):\n" + tail(err or out))
    results = {}
    for prog in PROGRAMS:
        d = work / "rtl" / prog
        d.mkdir()
        shutil.copy(PROGRAMS_DIR / f"{prog}.hex", d / "program.mem")
        rc, out, err = run(["vvp", "-n", str(sim)], cwd=d, timeout=900, stdout_path=d / "trace.txt")
        if rc != 0:
            raise FlowError(f"RTL simulation of {prog} failed:\n" + tail(err or out))
        r = parse_run(out)
        exp = [Retire(ln) for ln in (PROGRAMS_DIR / f"{prog}.trace").read_text().splitlines()
               if ln.startswith("[")]
        msgs = compare(r["retires"], exp, "yours", "expected")
        if r["problem"] or msgs:
            raise FlowError(
                f"Your design does not run {prog} correctly in RTL simulation (before synthesis).\n"
                + (f"  {r['problem']}\n" if r["problem"] else "")
                + "\n".join(msgs)
                + f"\n  Full trace: {d / 'trace.txt'}\n"
                  "  Fix this in simulation first; synthesis needs a working design.")
        results[prog] = r
        log(f"      {prog}: {r['retired']} instructions, {r['cycles']} cycles, trace matches")
    return results


def synth_step(files, work: Path):
    d = work / "synth"
    d.mkdir()
    (d / "rtl_files.txt").write_text("\n".join(map(str, files)) + "\n")
    params = " ".join(f"{k} {v}" for k, v in HART_PARAMS.items())
    rc, out, err = run(["yosys", "-q", "-l", "yosys.log", "-c", str(FLOW_DIR / "synth.tcl")], cwd=d,
                       timeout=4 * 3600,
                       env={"LIB": str(LIBERTY), "RTL_LIST": str(d / "rtl_files.txt"), "PARAMS": params})
    if rc != 0:
        ylog = (d / "yosys.log").read_text(errors="replace") if (d / "yosys.log").exists() else ""
        check = (d / "check.txt").read_text(errors="replace") if (d / "check.txt").exists() else ""
        if "Found and reported" in check and "0 problems" not in check:
            # One line per signal, not per bit: "...drivers for <sig> [bit]:".
            problems = {}
            for ln in check.splitlines():
                if not ln.startswith("Warning:"):
                    continue
                key = re.sub(r" \[\d+\]:?$", "", ln.rstrip(":"))
                problems[key] = problems.get(key, 0) + 1
            shown = [f"{k}  ({n} bits)" if n > 1 else k for k, n in list(problems.items())[:15]]
            raise FlowError(
                "Your design is not synthesizable: Yosys found problems with no hardware equivalent.\n"
                + "\n".join("    " + ln for ln in shown)
                + ("\n    ..." if len(problems) > 15 else "")
                + "\n  'multiple conflicting drivers' means one signal is assigned in more than one\n"
                  "  always block (or by an assign and an always block). Simulators accept this, but\n"
                  "  real hardware cannot. Assign each signal in exactly one always block.\n"
                  "  'logic loop' means a combinational loop: an always @(*) or assign whose output\n"
                  "  feeds back into its own inputs without a flip-flop in between.\n"
                  f"  Full report: {d / 'check.txt'}")
        errs = [ln for ln in ylog.splitlines() if "ERROR" in ln]
        raise FlowError("Synthesis (Yosys) failed:\n" + tail("\n".join(errs) or err or ylog, 15)
                        + f"\n  Full log: {d / 'yosys.log'}")
    stat = (d / "stat.txt").read_text()
    cells = int(re.search(r"^\s*(\d+)\s+\S+\s+cells\s*$", stat, re.M).group(1))
    latches = sum(int(m.group(1)) for m in re.finditer(r"^\s*(\d+)\s+\S+\s+sky130_fd_sc_hd__dl\w+", stat, re.M))
    return d / "netlist.v", cells, latches


def analyze(netlist: Path, d: Path, vcd: Path | None):
    env = {"PDK_CELLS": str(PDK_CELLS), "NETLIST": str(netlist), "CLK_PERIOD_NS": str(CLK_PERIOD_NS)}
    if vcd:
        env.update({"VCD": str(vcd), "VCD_SCOPE": "hart_tb/dut"})
    rc, out, err = run(["openroad", "-no_init", "-exit", str(FLOW_DIR / "analyze.tcl")], cwd=d,
                       timeout=3600, env=env, stdout_path=d / "openroad.log")
    m = re.search(r"^RESULT (\S+) (\S+) (\S+) (\S+) (\S+)$", out, re.M)
    if rc != 0 or not m:
        raise FlowError("Power analysis (OpenROAD) failed:\n" + tail(err or out, 15)
                        + f"\n  Full log: {d / 'openroad.log'}")
    area, internal, switching, leakage, total = map(float, m.groups())
    if vcd:
        # Guard: without activity on (nearly) every cell pin, OpenSTA falls back
        # to guessed activity and the dynamic power is meaningless.
        a = re.search(r"Annotated (\d+) pin activities", out)
        pins = int(re.search(r"^RESULT_PINS (\d+)$", out, re.M).group(1))
        if not a or int(a.group(1)) < 0.9 * pins:
            raise FlowError(f"Power analysis matched switching activity to only "
                            f"{a.group(1) if a else 0} of {pins} cell pins; the flow is broken "
                            f"(not your design). Tell the course staff.\n  Log: {d / 'openroad.log'}")
    return {"area_um2": area, "internal_w": internal, "switching_w": switching,
            "leakage_w": leakage, "total_w": total}


def gate_level_step(netlist: Path, work: Path, rtl_results, jobs, keep_vcd):
    d = work / "gate"
    d.mkdir()
    # Flip-flops start at 0, as real ones start at some 0/1 value: without
    # this, registers the design never resets stay x forever in simulation.
    prims = []
    current = None
    for line in (CELL_MODELS / "primitives.v").read_text().splitlines():
        if line.startswith("primitive"):
            current = line.split()[1]
        prims.append(line)
        if line.strip() == "reg Q;" and current and re.search(r"udp_(dff|dlatch)", current):
            prims.append("    initial Q = 1'b0;")
    (d / "primitives_init.v").write_text("\n".join(prims) + "\n")

    sim = d / "gate.vvp"
    rc, out, err = run(["iverilog", "-g2012", "-DFUNCTIONAL", "-DGATE_LEVEL", *defines(),
                        '-DVCD_FILE="activity.vcd"', "-I", str(work / "tb"), "-s", "hart_tb", "-o", str(sim),
                        str(d / "primitives_init.v"), str(CELL_MODELS / "sky130_fd_sc_hd.v"),
                        str(netlist), str(FLOW_DIR / "main_memory.v"), str(FLOW_DIR / "flow_tb.v")],
                       cwd=d, timeout=1800)
    if rc != 0:
        raise FlowError("The synthesized netlist does not compile for gate-level simulation:\n"
                        + tail(err or out, 15))

    def one_program(prog):
        pd = d / prog
        pd.mkdir()
        shutil.copy(PROGRAMS_DIR / f"{prog}.hex", pd / "program.mem")
        t0 = time.time()
        rc, out, err = run(["vvp", "-n", str(sim)], cwd=pd, timeout=4 * 3600,
                           stdout_path=pd / "trace.txt")
        if rc != 0:
            raise FlowError(f"Gate-level simulation of {prog} failed:\n" + tail(err or out, 15))
        r = parse_run(out)
        rtl = rtl_results[prog]
        msgs = compare(r["retires"], rtl["retires"], "netlist", "RTL")
        if r["problem"] or msgs or r["cycles"] != rtl["cycles"]:
            detail = ""
            if r["problem"]:
                detail += f"  {r['problem']}\n"
            if not msgs and not r["problem"]:
                detail += f"  cycles: RTL {rtl['cycles']}, netlist {r['cycles']}\n"
            raise FlowError(
                f"The synthesized netlist does not behave like your RTL on {prog}.\n" + detail
                + "\n".join(msgs)
                + "\n  Synthesis kept something different from what the simulator ran. Common causes:\n"
                  "  initial blocks or delays (#) in design code (synthesis ignores them),\n"
                  "  incomplete sensitivity lists, latches, or relying on x values.\n"
                  f"  Netlist trace: {pd / 'trace.txt'}")
        sim_s = time.time() - t0
        power = analyze(netlist, pd, pd / "activity.vcd")
        if not keep_vcd:
            (pd / "activity.vcd").unlink(missing_ok=True)
        log(f"      {prog}: netlist matches RTL ({r['cycles']} cycles, simulated in {sim_s:.0f} s), "
            f"{(power['internal_w'] + power['switching_w']) * 1e3:.2f} mW dynamic")
        return prog, r, power

    def static():
        sd = d / "static"
        sd.mkdir()
        return analyze(netlist, sd, None)

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        static_f = ex.submit(static)
        futs = [ex.submit(one_program, p) for p in PROGRAMS]
        results = {}
        for f in futs:
            prog, r, power = f.result()
            results[prog] = (r, power)
        return static_f.result(), results


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _seal_key():
    return bytes(a ^ b for a, b in zip(bytes.fromhex(_RECORD_SALT), b"".join(w.to_bytes(4, "big") for w in _W)))


def normalize(text):
    """What the seal covers: line endings and trailing spaces do not count,
    so the file survives being opened and saved on another system."""
    return "\n".join(ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")).strip("\n")


def seal(summary_lines, payload: dict):
    """-> (data_lines, seal_hex). DATA is the compressed, base64-encoded JSON
    record; SEAL is HMAC-SHA256 over the summary text and the DATA text, so
    an edit anywhere in the file breaks it."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    data = base64.b64encode(zlib.compress(raw, 9)).decode()
    covered = normalize("\n".join(summary_lines)) + "\n" + data
    mac = hmac.new(_seal_key(), covered.encode(), hashlib.sha256).hexdigest()
    return textwrap.wrap(data, 76), mac


def write_report(out_dir: Path, payload: dict):
    p = payload
    lines = [
        "=" * 78,
        " Phase 9 synthesis report",
        "=" * 78,
        " Everything in this file is covered by the seal at the bottom. Any edit",
        " invalidates it, and the grader then rejects the file.",
        "",
        f" Generated        {p['generated_utc']}",
        f" Flow             {p['flow_version']}  (image {p['image']})",
        f" Cell library     sky130_fd_sc_hd, typical corner (25 C, 1.80 V)",
        f" Clock            {1000 / p['config']['clock_period_ns']:.0f} MHz ({p['config']['clock_period_ns']} ns)",
        f" Cache setting    {p['config']['hart_params']['CACHE_SIZE']} KB, "
        f"{p['config']['hart_params']['NUM_WAYS']}-way (set by the flow)",
        " Cache storage    "
        + ", ".join(f"{n} {a['entries']} x {a['width']}" for n, a in p["cache_storage"].items())
        + " bits, outside the design",
        "                  (the storage itself is not counted in area or power)",
        "",
        f" Area             {p['area_um2']:,.0f} um^2  ({p['area_um2'] / 1e6:.3f} mm^2), {p['cells']:,} cells",
        f" Leakage power    {p['leakage_w'] * 1e6:.3f} uW",
    ]
    if p["latches"]:
        lines.append(f" Warning          {p['latches']} latch cells in the netlist (usually an "
                     "incomplete always @(*))")
    lines += ["", f" {'Program':<11}{'Instructions':>13}{'Cycles':>10}{'IPC':>9}{'Dynamic power':>17}"]
    for name, r in p["programs"].items():
        lines.append(f" {name:<11}{r['instructions']:>13,}{r['cycles']:>10,}{r['ipc']:>9.4f}"
                     f"{r['dynamic_w'] * 1e3:>14.3f} mW")
    a = p["overall"]
    lines.append(f" {'Overall':<11}{a['instructions']:>13,}{a['cycles']:>10,}{a['ipc']:>9.4f}"
                 f"{a['dynamic_w'] * 1e3:>14.3f} mW")
    lines += ["", " IPC = instructions / cycles. Overall IPC = total instructions / total cycles;",
              " overall dynamic power = mean of the three programs.",
              "", f" Design fingerprint  {p['design_fingerprint']}", " Source files (SHA-256):"]
    for name, h in p["files"].items():
        lines.append(f"   {h}  {name}")
    lines.append("=" * 78)
    data_lines, mac = seal(lines, p)
    lines += ["-----BEGIN SEALED RECORD-----", *data_lines, f"SEAL {mac}",
              "-----END SEALED RECORD-----", ""]
    path = out_dir / "synthesis_report.log"
    path.write_text("\n".join(lines))
    return path, lines


_RECORD_SALT = "d39f2d13563360be449e1ddf13afd01276c3468b4573f1e27f43e57e123d8dd9"


# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--design", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--jobs", type=int, default=3, help="parallel gate-level simulations (default 3)")
    ap.add_argument("--keep-vcd", action="store_true", help="keep the activity VCDs (large)")
    args = ap.parse_args()

    design = args.design.resolve()
    out = args.out.resolve()
    work = out / "work"
    if work.exists():
        shutil.rmtree(work)
    (out / "synthesis_report.log").unlink(missing_ok=True)
    work.mkdir(parents=True)

    t_start = time.time()

    def step(n, text):
        log(f"[{n}/5] {text}  ({time.time() - t_start:.0f} s)")

    try:
        step(1, "Collecting design files and checking the cache storage")
        files = collect_design(design)
        rel = {str(f.relative_to(design)): sha256_file(f) for f in files}
        for name in rel:
            log(f"      {name}")
        arrays = check_step(files, design, work)
        for n, a in arrays.items():
            log(f"      cache storage '{n}': {a['entries']} x {a['width']} bits (outside the design)")

        step(2, "RTL simulation of the three programs")
        rtl_results = rtl_step(files, work)

        step(3, "Synthesis with Yosys (usually a few minutes)")
        netlist, cells, latches = synth_step(files, work)
        log(f"      {cells:,} cells")

        step(4, "Gate-level simulation and power analysis with OpenROAD (the long step)")
        static, gl = gate_level_step(netlist, work, rtl_results, args.jobs, args.keep_vcd)

        step(5, "Writing the report")
    except FlowError as e:
        if not args.keep_vcd:          # ~600 MB each; traces and logs are kept
            for vcd in work.rglob("activity.vcd"):
                vcd.unlink(missing_ok=True)
        log("")
        log("FAILED: " + host_paths(str(e), out))
        log("")
        log("No report was written. Fix the problem above and run the script again.")
        return 1

    programs = {}
    for prog in PROGRAMS:
        r, power = gl[prog]
        programs[prog] = {"instructions": r["retired"], "cycles": r["cycles"],
                          "ipc": r["retired"] / r["cycles"],
                          "dynamic_w": power["internal_w"] + power["switching_w"],
                          "internal_w": power["internal_w"], "switching_w": power["switching_w"],
                          "leakage_w": power["leakage_w"]}
    tot_i = sum(v["instructions"] for v in programs.values())
    tot_c = sum(v["cycles"] for v in programs.values())
    fingerprint = hashlib.sha256("".join(f"{h}  {n}\n" for n, h in rel.items()).encode()).hexdigest()
    flow_files = sorted([*FLOW_DIR.glob("*.py"), *FLOW_DIR.glob("*.tcl"), *FLOW_DIR.glob("*.v"),
                         *PROGRAMS_DIR.glob("*")])
    payload = {
        "format": 1,
        "flow_version": FLOW_VERSION,
        "status": "complete",
        "generated_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "image": os.environ.get("PHASE9_IMAGE", "unknown"),
        "tools": {"yosys": tool_version(["yosys", "-V"]), "openroad": tool_version(["openroad", "-version"]),
                  "iverilog": tool_version(["iverilog", "-V"])},
        "config": {"cell_library": LIBERTY.name, "clock_period_ns": CLK_PERIOD_NS,
                   "hart_params": HART_PARAMS},
        "area_um2": static["area_um2"],
        "cells": cells,
        "latches": latches,
        "cache_storage": {n: {"entries": a["entries"], "width": a["width"]} for n, a in arrays.items()},
        "leakage_w": static["leakage_w"],
        "programs": programs,
        "overall": {"instructions": tot_i, "cycles": tot_c, "ipc": tot_i / tot_c,
                    "dynamic_w": sum(v["dynamic_w"] for v in programs.values()) / len(programs)},
        "files": rel,
        "design_fingerprint": fingerprint,
        "flow_fingerprint": hashlib.sha256(
            "".join(f"{sha256_file(f)}  {f.name}\n" for f in flow_files).encode()).hexdigest(),
        "runtime_s": round(time.time() - t_start),
    }
    path, lines = write_report(out, payload)
    log("")
    log("\n".join(lines[:lines.index("-----BEGIN SEALED RECORD-----")]))
    log(f"Done in {time.time() - t_start:.0f} s. Submit this file: {host_paths(str(path), out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
