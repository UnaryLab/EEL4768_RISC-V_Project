# Phase 8 documentation

You can find the documentation and problem descriptions for phase eight in `phase_8/documentation/phase_8.pdf`. Be sure to **read all pages** of the PDF. Start from your phase 7 design, with any extra credit changes. There are two parts to this phase:

1. Make your design synthesizable (Section 4.1 of the PDF)
2. Move your cache's storage out of the design, onto new storage ports of `hart` (Sections 4.2 to 4.4 of the PDF)

Nothing else changes. Your processor must still run every program exactly as before.

Your submission is one file:

- `synthesis_report.log`, the report that `scripts/synth_report.sh` writes

Submit it exactly as the script wrote it. A seal at the bottom of the file covers everything in it, so any edit makes the grader reject the file. To change your results, change your design and run the script again.

There are no skeletons this phase. You name the storage ports after the arrays you choose, so the new `hart` ports depend on your design.

The PDF's `documentation/README.md` is this file. The `PHASE9_JOBS` variable is spelled with a 9 in the PDF and here, because that's the name the script reads.

> **This phase uses Docker instead of the conda environment.**

# Rubric
| Category | Points |
| -------- | -------- |
| Phase 8 submission    | 4    |
| Total | 4 |

# Install

The tools for this phase (Yosys, OpenROAD, Icarus Verilog and the SkyWater 130 nm cell library) come in one Docker image, so Docker is the only program you install. You don't need a Docker account. The script downloads the image (about 200 MB) the first time you run it.

Your computer needs about 3 GB of free disk space, and Docker needs at least 4 GB of memory. Section 6.1 of the PDF walks through each step below.

### MacOS

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) for your type of Mac (Apple silicon or Intel). In **Settings**, then **Resources**, set **Memory** to at least 4 GB. Docker Desktop must be running whenever you run the script. If macOS asks whether Docker can access a folder, click **Allow**, or Docker can't read your design.

### Windows

Docker runs on WSL 2 ([Windows subsystem for linux](https://learn.microsoft.com/en-us/windows/wsl/install)), which runs Ubuntu next to Windows. Run `wsl --install` in a PowerShell opened as administrator, restart, and create a Linux user when Ubuntu asks. Then install [Docker Desktop](https://www.docker.com/products/docker-desktop/), keeping **Use WSL 2 instead of Hyper-V** selected. In **Settings**, then **Resources**, then **WSL integration**, turn on Ubuntu. Docker Desktop must be running whenever you run the script.

Type every command in this phase into the Ubuntu terminal, not PowerShell. Clone the repository into your Ubuntu home folder (`~`), not under `/mnt/c`, which Linux reaches much more slowly. On a computer with less than 8 GB of memory, run the script with `PHASE9_JOBS=1` (see [Run the synthesis script](#run-the-synthesis-script)).

### Linux

On Ubuntu and Debian, run the commands below. For other distributions, see [Install Docker Engine](https://docs.docker.com/engine/install/).

```
sudo apt update
sudo apt install docker.io
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
```

Log out and back in afterward, so you can run Docker without `sudo`.

### Check the installation

```
docker run hello-world
```

It prints `Hello from Docker!`. If it can't connect to the Docker daemon, Docker Desktop isn't running, or on Linux you haven't logged back in since joining the `docker` group.

Then get this phase. If you already have the repository, run `git pull` in it instead.

```
git clone https://github.com/UnaryLab/EEL4768_RISC-V_Project
cd EEL4768_RISC-V_Project/phase_8/
```

If you have issues, please come to my office hours.

# Testing your work

`scripts/synth_report.sh` runs every check for this phase and writes the report you submit. Its first two steps take only seconds, so a run quickly shows whether your storage change works.

This folder holds:

- **`scripts/synth_report.sh`**: The script you run.
- **`source/flow/`**: The flow the script runs inside Docker, including its testbench `flow_tb.v` and main memory `main_memory.v`.
- **`source/programs/`**: The three benchmark programs (`program_N.hex`) and their expected retire traces (`program_N.trace`).

## Run the synthesis script

From `phase_8/`, run the script on the folder that holds your design:

```
scripts/synth_report.sh /path/to/your/design
```

The design folder holds `hart.v` and every module it uses, including subfolders such as `cache/`. The flow supplies its own testbench and main memory, and skips files named `hart_tb.v` and `main_memory.v`. Every other `.v` file in the folder is read as part of your design.

A run takes 10 to 15 minutes, most of it in the gate-level simulation. The script prints each step as it starts:

```
[1/5] Collecting design files and checking the cache storage
[2/5] RTL simulation of the three programs
[3/5] Synthesis with Yosys (usually a few minutes)
[4/5] Gate-level simulation and power analysis with OpenROAD (the long step)
[5/5] Writing the report
```

It ends with a summary (area, leakage, and the instructions, cycles, IPC and dynamic power of each program) and the path of the report, `phase_8/output/synthesis_report.log`. Each run clears `output/` first.

If Docker has less than 4 GB of memory, put `PHASE9_JOBS=1` in front of the command to run the programs one at a time:

```
PHASE9_JOBS=1 scripts/synth_report.sh /path/to/your/design
```

If the terminal answers `Permission denied`, run `chmod +x scripts/synth_report.sh` once from `phase_8/`, and try again.

## What each step checks

1. **Cache storage.** The module `cache` and every module inside it declare no memory arrays, and `hart`'s storage ports form complete arrays that hold at least the cache's data (Section 4.4 of the PDF).
2. **RTL simulation.** Your design runs the three programs in `source/programs/` with the flow's testbench. Each retire trace must match the expected trace, under the same rules as phase 7. A design that fails here isn't synthesized.
3. **Synthesis.** Yosys checks for code that has no hardware equivalent, then maps the design to sky130 cells. The most common problem is **multiple drivers**: one signal assigned in two different `always` blocks, for example a reset in one block and writes in another. The other is a **combinational loop**.
4. **Gate-level simulation.** The synthesized netlist runs the same programs. Its retire trace and cycle count must be exactly the same as your RTL's. Section 4.1 of the PDF lists what usually causes a difference.
5. **Measurement.** OpenROAD reports area and leakage power, and the dynamic power of each program from its switching activity.

If any step fails, the script prints why and **no report is written**. Fix the problem and run it again.

## Storage port example

This example, from the reference cache (shortened), moves one storage array out of the cache:

```verilog
// Before: storage inside the cache
reg [BLOCK_WIDTH-1:0] r_cache_data [0:NUM_LINES-1];
...
always @(posedge i_clk) ... r_cache_data[victim] <= i_mem_rd_data;

// After: new ports of cache (and of every module above it, up to hart)
input      [SRAM_LINES*BLOCK_WIDTH-1:0] i_sram_data,
output reg                              o_sram_data_we,
output reg [SRAM_IDX_W-1:0]             o_sram_data_waddr,
output reg [BLOCK_WIDTH-1:0]            o_sram_data_wdata,
...
// Read view: a wire array, so the reads stay as they were
wire [BLOCK_WIDTH-1:0] r_cache_data [0:NUM_LINES-1];
generate
    for (g = 0; g < NUM_LINES; g = g + 1) begin : gen_view
        assign r_cache_data[g] = i_sram_data[g*BLOCK_WIDTH +: BLOCK_WIDTH];
    end
endgenerate
// The write moves out of the clocked block into combinational logic
always @(*) begin
    o_sram_data_we    = 1'b0;
    o_sram_data_waddr = 0;
    o_sram_data_wdata = 0;
    if (fill) begin
        o_sram_data_we    = 1'b1;
        o_sram_data_waddr = victim;
        o_sram_data_wdata = i_mem_rd_data;
    end
end
```

Port widths in a module header can only use the module's parameters. Add derived parameters after the cache parameters, in `hart` and in each module on the way down to the cache. Nobody sets them, because they follow `CACHE_SIZE` and the rest. For example:

```verilog
parameter SRAM_LINES = (CACHE_SIZE * 1024 / BLOCK_SIZE / NUM_WAYS) * (1 << $clog2(NUM_WAYS)),
parameter SRAM_IDX_W = (SRAM_LINES > 1) ? $clog2(SRAM_LINES) : 1
```

The flow sets `hart`'s cache parameters to a 1 KB direct-mapped cache with 128-byte blocks, LRU replacement and no prefetch (Section 4.5 of the PDF). `hart` must still accept `CACHE_SIZE`, `NUM_WAYS`, `EVICT_POLICY`, `BLOCK_SIZE` and `PREFETCH_EN`.

## Your own testbench

Your testbench from phase 7 doesn't have the new storage ports. Each run of the script writes the storage it built for your design into `phase_8/output/work/tb/`:

- **`sram_decl.vh`**: Declares the storage. It uses your testbench's `i_clk` and `i_rst`, so include it after you declare them.
- **`sram_ports.vh`**: Connects the storage to `hart`'s ports. Include it in your `hart` instance, before your other port connections.

`source/flow/flow_tb.v` shows both includes. The storage matches the flow's 1 KB direct-mapped cache, so give your `hart` instance the same cache parameters. If you change your storage ports, run the script again to rebuild both files.

To run your own testbench, keep using the phase 7 conda environment (`conda activate eel4768_phase_7`), which has `iverilog` and `gtkwave`.

## Example

`phase_2/example/` holds two files:

- **`opmux.v`** -- a small combinational module: four inputs (`i_a`, `i_b`,
  `i_sel`, `i_en`), two outputs (`o_result`, `o_zero`), and a two-bit select
  choosing between `+`, `-`, `<<` and `>>`.
- **`opmux_tb.v`** -- a self-checking testbench for it. **This is the file to
  read.** It is commented as a walkthrough, and its structure is the one every
  testbench you write this semester will have.

## Run iverilog

To run the example testbench, follow the script below. To run your own verilog file and testbench, just replace the paths for the testbench and target file.

```
cd EEL4768_RISC-V_Project/phase_2/
iverilog -s opmux_tb -o sim example/opmux_tb.v example/opmux.v
./sim
```

For phase 8, run the synthesis script once so that `output/work/tb/` exists. Then pass that folder with `-I`, and list your testbench and every file your hart needs:

```
iverilog -g2005 -I /path/to/EEL4768_RISC-V_Project/phase_8/output/work/tb -s hart_tb -o sim hart_tb.v hart.v alu.v imm.v rf.v decoder.v fpu.v cdb_arb.v rat.v cache/*.v
./sim
```

`-I` names the folder to search for included files, `-s` names the top module to elaborate, `-o` names the simulator to write, and
every source file the design needs is listed after them. `-g2005` compiles
the files as Verilog-2005.

Running the example prints:

```
========== opmux testbench ==========
--- add ---
[PASS] add: 7 + 9
[PASS] add: 0 + 0 sets zero
...
212 passed, 0 failed
ALL TESTS PASSED
```

## Waveforms

The example also writes `opmux.vcd`:

```
gtkwave opmux.vcd
```

Add `$dumpfile`/`$dumpvars` to your own testbench the same way to get a waveform of your hart.

This outputs a waveform, similar to the ones from digital systems, to view. This is helpful for debugging.

## Remove the Docker image

When the phase is over, this command removes the course image:

```
docker image rm ghcr.io/fdn1010/comparch-synth:2026.11
```
