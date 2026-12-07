# Phase 9 synthesis: Verilog -> sky130_fd_sc_hd gate-level netlist (Yosys).
# Run by run_flow.py inside the work directory:  yosys -c synth.tcl
#
# Environment (set by run_flow.py):
#   LIB        Liberty file of the cell library
#   RTL_LIST   file with one Verilog path per line
#   PARAMS     hart parameters to fix, "NAME VALUE NAME VALUE ..."
#
# Outputs: check.txt (design problems), stat.txt (cells and area), netlist.v

yosys -import

set lib $::env(LIB)
set fh [open $::env(RTL_LIST)]
foreach f [split [string trim [read $fh]] "\n"] { read_verilog -defer $f }
close $fh

set chparams {}
foreach {name value} $::env(PARAMS) { lappend chparams -chparam $name $value }
hierarchy -check -top hart {*}$chparams

# Design checks on the elaborated design, before any optimization: a signal
# driven from two places (e.g. one array written in two always blocks) or a
# combinational loop has no hardware equivalent. -assert turns every problem
# found into an error.
yosys proc
flatten
tee -o check.txt check -assert

# Generic synthesis, then map to the cell library: flip-flops first, then
# all combinational logic with ABC.
synth -top hart -noabc
dfflibmap -liberty $lib
abc -liberty $lib
opt_clean -purge

# Constant drivers become tie cells; leftover undriven bits become 0.
hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO
setundef -zero
splitnets
opt_clean -purge

tee -o stat.txt stat -liberty $lib
write_verilog -noattr -noexpr -nohex -nodec netlist.v
