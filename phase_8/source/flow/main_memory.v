// Main (backing) memory for the data cache. Behavioral model, not meant for synthesis.
// Provenance: phase_5/cache_fixed/MAIN_MEMORY.v → phase_7/source/rtl/cache/ (2026-10-13).
// TB / SoC side (not DUT). See documentation/CACHE_INTEGRATION_PLAN.md.
//
// Block interface, matching cache.v's memory side:
//  * Read : pipelined. Every rising edge with i_rd = 1 accepts a read of the line at i_rd_addr
//           (line aligned); exactly LATENCY rising edges later o_valid goes high for one cycle
//           with that whole line on o_rd_data. A new read can be accepted every cycle (the cache
//           sends a demand read and then a prefetch read); answers come back in order.
//  * Write: on every rising edge with i_wr = 1, the bytes of i_wr_data whose i_wr_be bit is 1
//           are written at i_wr_addr (all ones = dirty line write-back, some = write-through).
//           Writes are applied before a read in the same edge is accepted or answered, so a
//           read always sees every earlier write.
//  * Addresses wrap at MEM_BYTES (must be a power of 2).
// Initial contents: one hex byte per line from INIT_FILE ("" = all zero).
module main_memory #(
    parameter MEM_BYTES   = 65536,          // bytes, power of 2
    parameter BLOCK_SIZE  = 128,            // bytes per cache line (must match CACHE)
    parameter BLOCK_WIDTH = BLOCK_SIZE * 8,
    parameter LATENCY     = 3,              // rising edges from accepting a read to o_valid (>= 1)
    parameter INIT_FILE   = "data.txt"
) (
    input                        i_clk,
    input                        i_rstn,
    input                        i_rd,
    input      [31:0]            i_rd_addr,
    input                        i_wr,
    input      [31:0]            i_wr_addr,
    input      [BLOCK_WIDTH-1:0] i_wr_data,
    input      [BLOCK_SIZE-1:0]  i_wr_be,
    output reg                   o_valid,
    output reg [BLOCK_WIDTH-1:0] o_rd_data,
    output                       o_ready
);
    localparam ADDR_MASK = MEM_BYTES - 1;

    reg [7:0] mem [0:MEM_BYTES-1];

    integer ik;
    initial begin
        if (LATENCY < 1)
            $display("main_memory: LATENCY must be >= 1 (got %0d)", LATENCY);
        if ((MEM_BYTES & (MEM_BYTES - 1)) != 0)
            $display("main_memory: MEM_BYTES must be a power of 2 (got %0d)", MEM_BYTES);
        for (ik = 0; ik < MEM_BYTES; ik = ik + 1) mem[ik] = 8'h00;
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end

    assign o_ready = 1'b1;   // always able to take a request (CACHE does not use it)

    // Read pipeline: stage k holds a read accepted k+1 edges ago.
    reg        p_valid [0:LATENCY-1];
    reg [31:0] p_addr  [0:LATENCY-1];
    integer    b, k;

    always @(posedge i_clk or negedge i_rstn) begin
        if (!i_rstn) begin
            o_valid   <= 1'b0;
            o_rd_data <= {BLOCK_WIDTH{1'b0}};
            for (k = 0; k < LATENCY; k = k + 1) begin
                p_valid[k] <= 1'b0;
                p_addr[k]  <= 32'h0;
            end
        end else begin
            // 1. writes first (blocking, so a read answered below sees them)
            if (i_wr)
                for (b = 0; b < BLOCK_SIZE; b = b + 1)
                    if (i_wr_be[b]) mem[(i_wr_addr + b) & ADDR_MASK] = i_wr_data[b*8 +: 8];
            // 2. answer the read accepted LATENCY edges ago
            o_valid <= p_valid[LATENCY-1];
            if (p_valid[LATENCY-1])
                for (b = 0; b < BLOCK_SIZE; b = b + 1)
                    o_rd_data[b*8 +: 8] <= mem[(p_addr[LATENCY-1] + b) & ADDR_MASK];
            // 3. move the pipeline along and accept a new read
            for (k = LATENCY - 1; k > 0; k = k - 1) begin
                p_valid[k] <= p_valid[k-1];
                p_addr[k]  <= p_addr[k-1];
            end
            p_valid[0] <= i_rd;
            p_addr[0]  <= i_rd_addr;
        end
    end
endmodule
