`timescale 1ns / 1ps

// Phase 9 synthesis-flow testbench: Phase 7's hart_tb.v with these changes:
//   * `GATE_LEVEL: the DUT is the synthesized netlist, which has no Verilog
//     parameters (they were fixed during synthesis), so none are passed.
//     For RTL, the cache parameters come from `CACHE_KB / `CACHE_WAYS /
//     `CACHE_POLICY, the same values synthesis uses.
//   * The clock period is `CLK_PERIOD_NS (the same period the power analysis
//     uses), so the switching activity in the VCD is per real clock cycle.
//   * `VCD_FILE: dump every DUT net from the end of reset to the halt, for
//     OpenSTA's read_vcd (dynamic power).
//   * Outputs are sampled on the falling clock edge (the values the rising
//     edge left behind), which is race-free for both RTL and gate-level DUTs.
//     The cycle count is the same as Phase 7's testbench (checked on the
//     Phase 7 reference).
//   * The clock starts low (see the initial block).
//   * The data cache's storage is here, outside the design: run_flow.py
//     generates sram_decl.vh (the arrays) and sram_ports.vh (their
//     connections to hart's i_sram_* / o_sram_* ports) for each design.
//   * i_mem_ready is connected only if hart has it (optional_ports.vh):
//     Phase 7's hart no longer needs it (main memory is always ready).
// The CDB (COMPLETE) lines are not printed; only retire lines are compared.

`ifndef CLK_PERIOD_NS
`define CLK_PERIOD_NS 20
`endif
// Cache setting for the RTL run; synthesis fixes the same values (run_flow.py).
`ifndef CACHE_KB
`define CACHE_KB 1
`endif
`ifndef CACHE_WAYS
`define CACHE_WAYS 1
`endif
`ifndef CACHE_POLICY
`define CACHE_POLICY 0
`endif

module hart_tb ();

    localparam BLOCK_SIZE  = 128;
    localparam MEM_BYTES   = 65536;
    localparam MEM_LATENCY = 3;
    localparam IMEM_WORDS  = 4096;
    localparam IMEM_ABITS  = 12;
    localparam BLOCK_WIDTH = BLOCK_SIZE * 8;
    localparam MAX_CYCLES  = 100000;

    reg i_clk;
    reg i_rst;

`include "sram_decl.vh"

    wire [31:0] o_imem_raddr;
    reg  [31:0] i_imem_rdata;

    wire                        o_mem_rd, o_mem_wr;
    wire [31:0]                 o_mem_rd_addr, o_mem_wr_addr;
    wire [BLOCK_WIDTH-1:0]      o_mem_wr_data;
    wire [BLOCK_SIZE-1:0]       o_mem_wr_be;
    wire                        i_mem_valid, i_mem_ready;
    wire [BLOCK_WIDTH-1:0]      i_mem_rd_data;

    wire        o_retire_valid;
    wire [31:0] o_retire_inst;
    wire        o_retire_trap;
    wire        o_retire_halt;
    wire [ 4:0] o_retire_rs1_raddr;
    wire [31:0] o_retire_rs1_rdata;
    wire [ 4:0] o_retire_rs2_raddr;
    wire [31:0] o_retire_rs2_rdata;
    wire [ 4:0] o_retire_rd_waddr;
    wire [31:0] o_retire_rd_wdata;
    wire [31:0] o_retire_pc;
    wire [31:0] o_retire_next_pc;

    wire [31:0] o_retire_dmem_addr;
    wire        o_retire_dmem_ren;
    wire        o_retire_dmem_wen;
    wire [ 3:0] o_retire_dmem_mask;
    wire [31:0] o_retire_dmem_wdata;
    wire [31:0] o_retire_dmem_rdata;

    wire        o_complete_valid;
    wire [ 2:0] o_complete_tag;
    wire [ 4:0] o_complete_rd;
    wire [31:0] o_complete_value;
    wire [31:0] o_complete_pc;

    wire [ 4:0] o_retire_frs1_raddr, o_retire_frs2_raddr, o_retire_frs3_raddr;
    wire [31:0] o_retire_frs1_rdata, o_retire_frs2_rdata, o_retire_frs3_rdata;
    wire        o_retire_frd_wen;
    wire [ 4:0] o_retire_frd_waddr;
    wire [31:0] o_retire_frd_wdata;
    wire [ 4:0] o_retire_fflags;

`ifdef GATE_LEVEL
    hart dut (
`else
    hart #(
        .RESET_ADDR(32'h00400000),
        .BLOCK_SIZE(BLOCK_SIZE),
        .EVICT_POLICY(`CACHE_POLICY),
        .NUM_WAYS(`CACHE_WAYS),
        .CACHE_SIZE(`CACHE_KB),
        .PREFETCH_EN(0)
    ) dut (
`endif
`include "sram_ports.vh"
`include "optional_ports.vh"
        .i_clk        (i_clk),
        .i_rst        (i_rst),
        .o_imem_raddr (o_imem_raddr),
        .i_imem_rdata (i_imem_rdata),
        .i_mem_valid  (i_mem_valid),
        .i_mem_rd_data(i_mem_rd_data),
        .o_mem_rd     (o_mem_rd),
        .o_mem_wr     (o_mem_wr),
        .o_mem_rd_addr(o_mem_rd_addr),
        .o_mem_wr_addr(o_mem_wr_addr),
        .o_mem_wr_data(o_mem_wr_data),
        .o_mem_wr_be  (o_mem_wr_be),
        .o_retire_valid     (o_retire_valid),
        .o_retire_inst      (o_retire_inst),
        .o_retire_trap      (o_retire_trap),
        .o_retire_halt      (o_retire_halt),
        .o_retire_rs1_raddr (o_retire_rs1_raddr),
        .o_retire_rs1_rdata (o_retire_rs1_rdata),
        .o_retire_rs2_raddr (o_retire_rs2_raddr),
        .o_retire_rs2_rdata (o_retire_rs2_rdata),
        .o_retire_rd_waddr  (o_retire_rd_waddr),
        .o_retire_rd_wdata  (o_retire_rd_wdata),
        .o_retire_pc        (o_retire_pc),
        .o_retire_next_pc   (o_retire_next_pc),
        .o_retire_dmem_addr (o_retire_dmem_addr),
        .o_retire_dmem_ren  (o_retire_dmem_ren),
        .o_retire_dmem_wen  (o_retire_dmem_wen),
        .o_retire_dmem_mask (o_retire_dmem_mask),
        .o_retire_dmem_wdata(o_retire_dmem_wdata),
        .o_retire_dmem_rdata(o_retire_dmem_rdata),
        .o_complete_valid   (o_complete_valid),
        .o_complete_tag     (o_complete_tag),
        .o_complete_rd      (o_complete_rd),
        .o_complete_value   (o_complete_value),
        .o_complete_pc      (o_complete_pc),
        .o_retire_frs1_raddr(o_retire_frs1_raddr),
        .o_retire_frs1_rdata(o_retire_frs1_rdata),
        .o_retire_frs2_raddr(o_retire_frs2_raddr),
        .o_retire_frs2_rdata(o_retire_frs2_rdata),
        .o_retire_frs3_raddr(o_retire_frs3_raddr),
        .o_retire_frs3_rdata(o_retire_frs3_rdata),
        .o_retire_frd_wen   (o_retire_frd_wen),
        .o_retire_frd_waddr (o_retire_frd_waddr),
        .o_retire_frd_wdata (o_retire_frd_wdata),
        .o_retire_fflags    (o_retire_fflags)
    );

    // Which operands each retired instruction reads (from the instruction word).
    wire [6:0] r_op     = o_retire_inst[6:0];
    wire [6:0] r_funct7 = o_retire_inst[31:25];
    wire [2:0] r_funct3 = o_retire_inst[14:12];
    wire r_load_fp  = r_op == 7'b000_0111;
    wire r_store_fp = r_op == 7'b010_0111;
    wire r_fused    = (r_op == 7'b100_0011) || (r_op == 7'b100_0111) ||
                      (r_op == 7'b100_1011) || (r_op == 7'b100_1111);
    wire r_op_fp    = r_op == 7'b101_0011;
    wire r_csr      = (r_op == 7'b111_0011) && (r_funct3 != 3'b000);
    wire r_fp_from_int = r_op_fp && ((r_funct7 == 7'b1101000) || (r_funct7 == 7'b1111000));
    wire r_xrs1_only = (r_op == 7'b001_0011) || (r_op == 7'b000_0011) || (r_op == 7'b110_0111) ||
                       r_load_fp || r_store_fp || r_fp_from_int ||
                       (r_csr && (r_funct3[2] == 1'b0));
    wire r_xrs_none  = (r_op == 7'b011_0111) || (r_op == 7'b001_0111) || (r_op == 7'b110_1111) ||
                       (r_op == 7'b111_0011 && !r_xrs1_only) || r_fused || (r_op_fp && !r_fp_from_int);

    reg [31:0] imem [0:IMEM_WORDS-1];
    always @(*) i_imem_rdata = imem[o_imem_raddr[IMEM_ABITS+1:2]];

    main_memory #(
        .MEM_BYTES (MEM_BYTES),
        .BLOCK_SIZE(BLOCK_SIZE),
        .LATENCY   (MEM_LATENCY),
        .INIT_FILE ("")
    ) u_main_mem (
        .i_clk     (i_clk),
        .i_rstn    (~i_rst),
        .i_rd      (o_mem_rd),
        .i_rd_addr (o_mem_rd_addr),
        .i_wr      (o_mem_wr),
        .i_wr_addr (o_mem_wr_addr),
        .i_wr_data (o_mem_wr_data),
        .i_wr_be   (o_mem_wr_be),
        .o_valid   (i_mem_valid),
        .o_rd_data (i_mem_rd_data),
        .o_ready   (i_mem_ready)
    );

    integer i;
    integer cycles, run;
    integer num_instructions;
    initial begin
        // The clock starts low: a 1 at time 0 is an x->1 edge, which the
        // gate-level flip-flop models treat as a clock edge that loads x.
        i_clk = 0;
        i_rst = 0;
        for (i = 0; i < IMEM_WORDS; i = i + 1) imem[i] = 32'h0;

        $display("Loading program.");
        $readmemh("program.mem", imem);

        $display("Resetting hart.");
        @(negedge i_clk); i_rst = 1;
        @(negedge i_clk);
        @(negedge i_clk);
        @(negedge i_clk); i_rst = 0;

`ifdef VCD_FILE
        $dumpfile(`VCD_FILE);
        // All levels: OpenSTA's read_vcd matches activity by cell pin
        // (instance.port), which only exists inside the cell instances.
        $dumpvars(0, dut);
`endif

        // Starts at 1: Phase 7's testbench samples on the rising edge and so
        // sees the halt one edge later; this keeps the counts identical.
        cycles = 1;
        run = 1;
        num_instructions = 0;
        while (run) begin
            @(posedge i_clk);
            cycles = cycles + 1;
            @(negedge i_clk);

            if (o_retire_valid === 1'b1) begin
                num_instructions = num_instructions + 1;

                if (r_xrs_none)
                    $write("[%08h] %08h r[--]=-------- r[--]=--------", o_retire_pc, o_retire_inst);
                else if (r_xrs1_only)
                    $write("[%08h] %08h r[%2d]=%08h r[--]=--------",
                           o_retire_pc, o_retire_inst, o_retire_rs1_raddr, o_retire_rs1_rdata);
                else
                    $write("[%08h] %08h r[%2d]=%08h r[%2d]=%08h",
                           o_retire_pc, o_retire_inst,
                           o_retire_rs1_raddr, o_retire_rs1_rdata,
                           o_retire_rs2_raddr, o_retire_rs2_rdata);

                if (o_retire_rd_waddr != 5'd0)
                    $write(" w[%2d]=%08h", o_retire_rd_waddr, o_retire_rd_wdata);
                if (o_retire_dmem_ren)
                    $write(" l[%08h,%04b]=%08h", o_retire_dmem_addr, o_retire_dmem_mask, o_retire_dmem_rdata);
                if (o_retire_dmem_wen)
                    $write(" s[%08h,%04b]=%08h", o_retire_dmem_addr, o_retire_dmem_mask, o_retire_dmem_wdata);
                if (o_retire_trap)
                    $write(" TRAP");
                $display();

                if (o_retire_halt)
                    run = 0;
            end else if (o_retire_valid !== 1'b0) begin
                $display("ERROR: o_retire_valid is %b (X or Z) at cycle %0d.", o_retire_valid, cycles);
                run = 0;
            end

            if (cycles > MAX_CYCLES) begin
                $display("Program did not halt after %0d cycles, aborting.", MAX_CYCLES);
                run = 0;
            end
        end

`ifdef VCD_FILE
        $dumpflush;
`endif
        $display("Program halted after %0d cycles.", cycles);
        $display("Total instructions retired: %0d", num_instructions);
        $finish;
    end

    always
        #(`CLK_PERIOD_NS / 2.0) i_clk = ~i_clk;
endmodule
