# Phase 9 analysis: area and power of the synthesized netlist (OpenROAD /
# OpenSTA). Run by run_flow.py:  openroad -no_init -exit analyze.tcl
#
# Environment (set by run_flow.py):
#   PDK_CELLS      sky130_fd_sc_hd directory of the PDK
#   NETLIST        netlist.v from synth.tcl
#   CLK_PERIOD_NS  clock period for the power analysis
#   VCD, VCD_SCOPE optional: switching activity from a gate-level simulation
#                  (without them, OpenSTA's default activity is used, which
#                  is fine for area and leakage)
#
# Prints one machine-readable line:
#   RESULT area_um2 internal_W switching_W leakage_W total_W

set cells $::env(PDK_CELLS)
read_lef $cells/techlef/sky130_fd_sc_hd__nom.tlef
read_lef $cells/lef/sky130_fd_sc_hd.lef
read_liberty $cells/lib/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog $::env(NETLIST)
link_design hart

# Ideal clock (synthesis only: there is no clock tree yet).
create_clock -name clk -period $::env(CLK_PERIOD_NS) [get_ports i_clk]

if {[info exists ::env(VCD)]} {
    read_vcd -scope $::env(VCD_SCOPE) $::env(VCD)
}

report_power
set p [sta::design_power [sta::cmd_scene]]
set area_um2 [expr {[rsz::design_area] * 1e12}]
puts "RESULT_PINS [llength [get_pins -hierarchical *]]"
puts [format "RESULT %.3f %.9e %.9e %.9e %.9e" $area_um2 \
          [lindex $p 0] [lindex $p 1] [lindex $p 2] [lindex $p 3]]
