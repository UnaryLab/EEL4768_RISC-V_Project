# Phase 9 design check: elaborate the design (no synthesis) so run_flow.py can
# check the cache rule and find the cache storage ports.
# Run by run_flow.py inside the work directory:  yosys -c elab.tcl
#
# Environment (set by run_flow.py):
#   RTL_LIST   file with one Verilog path per line
#   PARAMS     hart parameters to fix, "NAME VALUE NAME VALUE ..."
#
# Outputs:
#   ports.txt          hart's ports (RTLIL: width, direction, name)
#   cache_modules.txt  the module named cache and every module under it, one
#                      per line (Yosys names; parameterized copies are named
#                      $paramod...\<module>...)

yosys -import

set fh [open $::env(RTL_LIST)]
foreach f [split [string trim [read $fh]] "\n"] { read_verilog -defer $f }
close $fh

set chparams {}
foreach {name value} $::env(PARAMS) { lappend chparams -chparam $name $value }
hierarchy -check -top hart {*}$chparams

tee -q -o ports.txt dump hart/x:*

proc read_names {path} {
    # Module names from a 'select -list' or 'ls' listing (objects inside a
    # module are listed as module/object and skipped).
    set fh [open $path]
    set names {}
    foreach ln [split [read $fh] "\n"] {
        set ln [string trim $ln]
        if {$ln eq "" || [string match "*modules:" $ln] || [string first "/" $ln] >= 0} continue
        lappend names $ln
    }
    close $fh
    return $names
}

tee -q -o modules.txt ls
set cache {}
foreach m [read_names modules.txt] {
    if {[regexp {^(\$paramod(\$[0-9a-f]+)?\\)?cache(\\.*)?$} $m]} { lappend cache $m }
}

# Add the modules instantiated inside, until nothing new turns up.
set frontier $cache
while {[llength $frontier] > 0} {
    set next {}
    foreach parent $frontier {
        tee -q -o sub.txt select -list $parent %M
        foreach m [read_names sub.txt] {
            if {[lsearch -exact $cache $m] < 0} { lappend cache $m; lappend next $m }
        }
    }
    set frontier $next
}
set fh [open cache_modules.txt w]
puts $fh [join $cache "\n"]
close $fh
