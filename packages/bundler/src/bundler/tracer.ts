/**
 * ERC-7562 validation tracer (geth-style JavaScript tracer, run with debug_traceCall). Original AgentRail code (MIT).
 *
 * It records only what the rules need, attributed to the "segment" that runs it: every call made directly by the
 * EntryPoint (depth 1) opens a segment (SenderCreator.createSender -> factory, sender.validateUserOp -> account,
 * paymaster.validatePaymasterUserOp -> paymaster). Code that runs in the EntryPoint frame itself (depth 0) is not
 * an entity's and is not recorded. Inside a segment it records, per segment:
 *   - counts of opcodes the rules restrict, and GAS results used other than as a *CALL gas argument (OP-012: the
 *     value is followed through SWAP / PUSH / unrelated ops, so via-IR's "GAS PUSH1 SWAP5 PUSH0 SWAP2 CALL" passes,
 *     while arithmetic, comparison, DUP or storing it fails; see ADR-035)
 *   - storage and transient-storage accesses by executing address (the proxy for DELEGATECALL): read / write
 *   - nested calls (type, target, selector, value, depth, gas used, error) and accesses to addresses without code
 *   - CREATE2 targets and out-of-gas frames
 * plus, globally, KECCAK256 preimages (<= 512 bytes) so the rules can recognise slots associated with an address.
 * Stack values are BigInt on Anvil (revm-inspectors); Number()/toString(16) also work with geth's bigInt.
 */
export const VALIDATION_TRACER = `{
  depth: 0, segments: [], seg: null, open: [], keccak: {}, nKeccak: 0, gasPos: [],
  IN: { ISZERO: 1, NOT: 1, BALANCE: 1, CALLDATALOAD: 1, EXTCODESIZE: 1, EXTCODEHASH: 1, BLOCKHASH: 1, BLOBHASH: 1,
    POP: 1, MLOAD: 1, SLOAD: 1, TLOAD: 1, JUMP: 1, SELFDESTRUCT: 1, CLZ: 1,
    ADD: 2, MUL: 2, SUB: 2, DIV: 2, SDIV: 2, MOD: 2, SMOD: 2, EXP: 2, SIGNEXTEND: 2, LT: 2, GT: 2, SLT: 2, SGT: 2,
    EQ: 2, AND: 2, OR: 2, XOR: 2, BYTE: 2, SHL: 2, SHR: 2, SAR: 2, KECCAK256: 2, SHA3: 2, MSTORE: 2, MSTORE8: 2,
    SSTORE: 2, TSTORE: 2, JUMPI: 2, RETURN: 2, REVERT: 2, LOG0: 2,
    ADDMOD: 3, MULMOD: 3, CALLDATACOPY: 3, CODECOPY: 3, RETURNDATACOPY: 3, MCOPY: 3, CREATE: 3, LOG1: 3,
    EXTCODECOPY: 4, CREATE2: 4, LOG2: 4, LOG3: 5, DELEGATECALL: 6, STATICCALL: 6, LOG4: 6, CALL: 7, CALLCODE: 7 },
  ZERO_IN: { STOP: 1, ADDRESS: 1, ORIGIN: 1, CALLER: 1, CALLVALUE: 1, CALLDATASIZE: 1, CODESIZE: 1, GASPRICE: 1,
    RETURNDATASIZE: 1, COINBASE: 1, TIMESTAMP: 1, NUMBER: 1, DIFFICULTY: 1, PREVRANDAO: 1, GASLIMIT: 1,
    CHAINID: 1, SELFBALANCE: 1, BASEFEE: 1, BLOBBASEFEE: 1, PC: 1, MSIZE: 1, GAS: 1, JUMPDEST: 1, INVALID: 1 },
  misuse: function (s, log, op) {
    s.gasMisuse++;
    if (s.gasMisuseAt.length < 4) s.gasMisuseAt.push({ addr: toHex(log.contract.getAddress()), pc: log.getPC(), next: op });
  },
  /* OP-012: follow each GAS result through the stack; it may only become a *CALL gas argument or be POPped. */
  trackGas: function (log, op, s) {
    var L = log.stack.length();
    var keep = [];
    for (var i = 0; i < this.gasPos.length; i++) {
      var g = this.gasPos[i];
      if (g.depth !== this.depth) { keep.push(g); continue; }
      g.steps++;
      if (op.indexOf("SWAP") === 0) {
        var n = Number(op.slice(4));
        if (g.p === L - 1) g.p = L - 1 - n; else if (g.p === L - 1 - n) g.p = L - 1;
        keep.push(g); continue;
      }
      if (op.indexOf("DUP") === 0) {
        if (g.p === L - Number(op.slice(3))) { this.misuse(s, log, op); continue; }
        keep.push(g); continue;
      }
      var k = this.IN[op];
      if (k === undefined) {
        if (op.indexOf("PUSH") === 0 || this.ZERO_IN[op] === 1) k = 0;
        else { this.misuse(s, log, op); continue; }
      }
      if (g.p >= L - k) {
        if ((this.CALLS[op] === 1 && g.p === L - 1) || (op === "POP" && g.p === L - 1)) continue;
        this.misuse(s, log, op);
        continue;
      }
      if (g.steps > 32) { this.misuse(s, log, op); continue; }
      keep.push(g);
    }
    this.gasPos = keep;
  },
  RECORD: { GASPRICE: 1, GASLIMIT: 1, DIFFICULTY: 1, PREVRANDAO: 1, TIMESTAMP: 1, BASEFEE: 1, BLOCKHASH: 1,
    NUMBER: 1, ORIGIN: 1, COINBASE: 1, SELFDESTRUCT: 1, BLOBHASH: 1, BLOBBASEFEE: 1, INVALID: 1, CREATE: 1,
    CREATE2: 1, BALANCE: 1, SELFBALANCE: 1 },
  CALLS: { CALL: 1, CALLCODE: 1, DELEGATECALL: 1, STATICCALL: 1 },
  EXTCODE: { EXTCODESIZE: 1, EXTCODEHASH: 1, EXTCODECOPY: 1 },
  hex40: function (v) { var h = v.toString(16); while (h.length < 40) h = "0" + h; return "0x" + h.slice(h.length - 40); },
  enter: function (f) {
    this.depth++;
    var input = toHex(f.getInput());
    var v = f.getValue();
    var call = { type: f.getType(), to: toHex(f.getTo()), sel: input.slice(0, 10), value: v === undefined ? "0" : v.toString(16),
      depth: this.depth, gasUsed: 0, err: null };
    if (this.depth === 1) {
      this.seg = { to: call.to, sel: call.sel, type: call.type, ops: {}, gasMisuse: 0, gasMisuseAt: [], storage: {}, calls: [],
        noCode: [], create2: [], oog: false, err: null, gasUsed: 0, out: "0x" };
      this.segments.push(this.seg);
    } else if (this.seg !== null) {
      this.seg.calls.push(call);
      this.open.push(call);
      if (call.type === "CREATE2") this.seg.create2.push(call.to);
    }
  },
  exit: function (r) {
    var d = this.depth;
    this.gasPos = this.gasPos.filter(function (g) { return g.depth < d; });
    var err = r.getError();
    if (this.seg !== null && err !== undefined && err !== null && String(err).indexOf("out of gas") >= 0) this.seg.oog = true;
    if (this.depth > 1 && this.open.length > 0) {
      var c = this.open.pop();
      c.gasUsed = Number(r.getGasUsed());
      c.err = err === undefined || err === null ? null : String(err);
      if (c.err !== null) c.out = toHex(r.getOutput()).slice(0, 1026);
    }
    if (this.depth === 1 && this.seg !== null) {
      this.seg.gasUsed = Number(r.getGasUsed());
      this.seg.err = err === undefined || err === null ? null : String(err);
      this.seg.out = toHex(r.getOutput()).slice(0, 2050);
      this.seg = null;
    }
    this.depth--;
  },
  step: function (log, db) {
    if (this.depth === 0 || this.seg === null) return;
    var op = log.op.toString();
    var s = this.seg;
    if (this.gasPos.length > 0) this.trackGas(log, op, s);
    if (op === "GAS") this.gasPos.push({ p: log.stack.length(), depth: this.depth, steps: 0 });
    if (this.RECORD[op] === 1) s.ops[op] = (s.ops[op] || 0) + 1;
    if (op === "SLOAD" || op === "SSTORE" || op === "TLOAD" || op === "TSTORE") {
      var addr = toHex(log.contract.getAddress());
      var key = (op.charAt(0) === "T" ? "t:" : "") + "0x" + log.stack.peek(0).toString(16);
      var m = s.storage[addr] || (s.storage[addr] = {});
      var kind = op === "SLOAD" || op === "TLOAD" ? "r" : "w";
      m[key] = m[key] === undefined ? kind : (m[key].indexOf(kind) >= 0 ? m[key] : "rw");
    } else if (op === "KECCAK256" || op === "SHA3") {
      var size = Number(log.stack.peek(1));
      if (size >= 32 && size <= 512 && this.nKeccak < 4096) {
        var off = Number(log.stack.peek(0));
        var pre = toHex(log.memory.slice(off, off + size));
        if (this.keccak[pre] === undefined) { this.keccak[pre] = 1; this.nKeccak++; }
      }
    } else if (this.CALLS[op] === 1 || this.EXTCODE[op] === 1) {
      var target = this.hex40(log.stack.peek(this.CALLS[op] === 1 ? 1 : 0));
      var t = toAddress(target);
      if (!isPrecompiled(t) && db.getCode(t).length === 0) s.noCode.push({ op: op, addr: target });
    }
  },
  fault: function () {},
  result: function (ctx) {
    return { segments: this.segments, keccak: Object.keys(this.keccak), out: toHex(ctx.output),
      err: ctx.error === undefined || ctx.error === null ? null : String(ctx.error) };
  }
}`;

export interface TraceCall {
  readonly type: string;
  readonly to: string;
  readonly sel: string;
  /** hex without 0x */
  readonly value: string;
  /** 2 = called by the segment's entry contract */
  readonly depth: number;
  readonly gasUsed: number;
  readonly err: string | null;
  /** revert data (truncated to 512 bytes) when err is set */
  readonly out?: string;
}

export interface TraceSegment {
  readonly to: string;
  readonly sel: string;
  readonly type: string;
  readonly ops: Readonly<Record<string, number>>;
  readonly gasMisuse: number;
  /** first occurrences: executing address, pc and opcode where a GAS result was misused */
  readonly gasMisuseAt?: readonly { readonly addr: string; readonly pc: number; readonly next: string }[];
  /** address -> slot ("0x.." or "t:0x.." for transient) -> "r" | "w" | "rw" */
  readonly storage: Readonly<Record<string, Readonly<Record<string, string>>>>;
  readonly calls: readonly TraceCall[];
  readonly noCode: readonly { readonly op: string; readonly addr: string }[];
  readonly create2: readonly string[];
  readonly oog: boolean;
  readonly err: string | null;
  readonly gasUsed: number;
  readonly out: string;
}

export interface ValidationTrace {
  readonly segments: readonly TraceSegment[];
  readonly keccak: readonly string[];
  readonly out: string;
  readonly err: string | null;
}
