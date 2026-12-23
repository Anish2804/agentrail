import { describe, expect, it } from "vitest";
import {
  concat,
  encodeAbiParameters,
  encodeErrorResult,
  keccak256,
  numberToHex,
  pad,
  toFunctionSelector,
  type Address,
  type Hex,
} from "viem";
import { entryPoint07Abi, toPackedUserOperation } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import { VALIDATION_TRACER, type TraceSegment, type ValidationTrace } from "../src/bundler/tracer.js";
import { associatedSlots, checkRules, SEL, SENDER_CREATOR, type RuleContext } from "../src/bundler/rules.js";
import {
  calcPreVerificationGas,
  gasFromTrace,
  INNER_HANDLE_OP_SELECTOR,
  POST_OP_SELECTOR,
  ExecutionReverted,
} from "../src/bundler/gas.js";
import { Reputation, REPUTATION } from "../src/bundler/reputation.js";
import { Mempool } from "../src/bundler/mempool.js";
import {
  decodeRevert,
  loadSimulations,
  parseValidationData,
  revertDataOf,
} from "../src/bundler/entrypoint.js";
import { opLogs, unpackUserOp } from "../src/bundler/lookup.js";
import { loadBundlerConfig } from "../src/bundler/config.js";
import { RemoteRateLimiter } from "../src/bundler/rpc.js";
import { dispatch, RpcError } from "../src/common/jsonrpc.js";
import { Registry } from "../src/common/metrics.js";
import { parseRpcUserOp } from "../src/common/userop.js";
import type { ValidatedOp } from "../src/bundler/validation.js";

const EP: Address = "0x0000000071727de22e5e9d8baf0edac6f37da032";
const SENDER: Address = "0x1111111111111111111111111111111111111111";
const FACTORY: Address = "0x2222222222222222222222222222222222222222";
const PAYMASTER: Address = "0x3333333333333333333333333333333333333333";
const OTHER: Address = "0x4444444444444444444444444444444444444444";
const ONE_ETH = 10n ** 18n;
const DAY = 86_400n;

// ------------------------------------------------------------------ helpers

function seg(partial: Partial<TraceSegment> & Pick<TraceSegment, "to" | "sel">): TraceSegment {
  return {
    type: "CALL",
    ops: {},
    gasMisuse: 0,
    storage: {},
    calls: [],
    noCode: [],
    create2: [],
    oog: false,
    err: null,
    gasUsed: 1000,
    out: "0x",
    ...partial,
  };
}
const accountSeg = (p: Partial<TraceSegment> = {}) => seg({ to: SENDER, sel: SEL.validateUserOp, ...p });
const paymasterSeg = (p: Partial<TraceSegment> = {}) =>
  seg({ to: PAYMASTER, sel: SEL.validatePaymasterUserOp, ...p });
const factorySeg = (p: Partial<TraceSegment> = {}) =>
  seg({ to: SENDER_CREATOR, sel: SEL.createSender, ...p });
const trace = (segments: TraceSegment[], keccak: string[] = []): ValidationTrace => ({
  segments,
  keccak,
  out: "0x",
  err: null,
});
const staked = { stake: ONE_ETH, unstakeDelaySec: DAY };
const unstaked = { stake: 0n, unstakeDelaySec: 0n };
function ctx(p: Partial<RuleContext> = {}): RuleContext {
  return {
    entryPoint: EP,
    sender: SENDER,
    paymaster: PAYMASTER,
    stakes: { account: unstaked, paymaster: staked },
    minStake: ONE_ETH,
    minUnstakeDelaySec: DAY,
    paymasterContextLength: 0,
    ...p,
  };
}
/** preimage keccak(addr || x) and its slot */
function assoc(addr: Address, x = 7n): { pre: Hex; slot: bigint } {
  const pre = concat([pad(addr), numberToHex(x, { size: 32 })]);
  return { pre, slot: BigInt(keccak256(pre)) };
}
const rules = (v: { rule: string }[]) => v.map((x) => x.rule);

function op(p: Partial<UserOp> = {}): UserOp {
  return {
    sender: SENDER,
    nonce: 0n,
    callData: "0xdeadbeef",
    callGasLimit: 100_000n,
    verificationGasLimit: 200_000n,
    preVerificationGas: 60_000n,
    maxFeePerGas: 2_000_000_000n,
    maxPriorityFeePerGas: 1_000_000_000n,
    signature: `0x${"11".repeat(85)}`,
    ...p,
  };
}

// ------------------------------------------------------------------ tracer (evaluated in-process with fake EVM objects)

interface FakeStep {
  op: string;
  stack: bigint[]; // bottom ... top
  addr?: Address;
  pc?: number;
  mem?: Hex;
  codeLen?: number;
}

function runTracer(script: (t: TracerApi) => void): ValidationTrace {
  const hexOf = (b: Uint8Array | string): string =>
    typeof b === "string" ? b : `0x${Buffer.from(b).toString("hex")}`;
  const toAddress = (s: string): string => s.toLowerCase();
  const isPrecompiled = (a: string): boolean => BigInt(a) > 0n && BigInt(a) <= 0x11n;
  // eslint-disable-next-line @typescript-eslint/no-implied-eval
  const make = new Function("toHex", "toAddress", "isPrecompiled", `return (${VALIDATION_TRACER});`) as (
    a: unknown,
    b: unknown,
    c: unknown,
  ) => TracerObj;
  const t = make(hexOf, toAddress, isPrecompiled);
  const api: TracerApi = {
    enter: (type, to, input = "0x", value = 0n) => {
      t.enter({
        getType: () => type,
        getTo: () => to,
        getInput: () => input,
        getValue: () => value,
        getFrom: () => EP,
        getGas: () => 1_000_000,
      });
    },
    exit: (gasUsed = 100, err?: string, out: Hex = "0x") => {
      t.exit({ getGasUsed: () => gasUsed, getError: () => err, getOutput: () => out });
    },
    step: (s: FakeStep) => {
      const stack = s.stack;
      t.step(
        {
          op: { toString: () => s.op },
          stack: { peek: (i: number) => stack[stack.length - 1 - i] ?? 0n, length: () => stack.length },
          contract: { getAddress: () => s.addr ?? SENDER },
          getPC: () => s.pc ?? 0,
          memory: { slice: () => s.mem ?? "0x" },
        },
        { getCode: () => ({ length: s.codeLen ?? 100 }) },
      );
    },
  };
  script(api);
  return t.result({ output: "0x", error: undefined });
}
interface TracerApi {
  enter(type: string, to: string, input?: Hex, value?: bigint): void;
  exit(gasUsed?: number, err?: string, out?: Hex): void;
  step(s: FakeStep): void;
}
interface TracerObj {
  enter(f: unknown): void;
  exit(r: unknown): void;
  step(log: unknown, db: unknown): void;
  result(ctx: unknown): ValidationTrace;
}

describe("validation tracer", () => {
  it("attributes depth-1 calls to segments and ignores EntryPoint code", () => {
    const t = runTracer((x) => {
      x.step({ op: "TIMESTAMP", stack: [] }); // depth 0: EntryPoint itself
      x.enter("CALL", SENDER, SEL.validateUserOp);
      x.step({ op: "NUMBER", stack: [] });
      x.step({ op: "SLOAD", stack: [5n] });
      x.step({ op: "SSTORE", stack: [1n, 5n] });
      x.step({ op: "TSTORE", stack: [1n, 9n] });
      x.exit(1234);
    });
    expect(t.segments).toHaveLength(1);
    const s = t.segments[0];
    expect(s?.sel).toBe(SEL.validateUserOp);
    expect(s?.ops).toEqual({ NUMBER: 1 });
    expect(s?.gasUsed).toBe(1234);
    expect(s?.storage[SENDER]).toEqual({ "0x5": "rw", "t:0x9": "w" });
  });

  it("records nested calls with gas, errors, CREATE2 and out-of-gas", () => {
    const t = runTracer((x) => {
      x.enter("CALL", SENDER_CREATOR, SEL.createSender);
      x.enter("CALL", FACTORY, "0x12345678");
      x.enter("CREATE2", SENDER, "0x60806040");
      x.exit(500);
      x.enter("STATICCALL", OTHER, "0xaabbccdd");
      x.exit(77, "out of gas", "0x");
      x.exit(900);
      x.exit(1000);
    });
    const s = t.segments[0];
    expect(s?.create2).toEqual([SENDER]);
    expect(s?.oog).toBe(true);
    expect(s?.calls.map((c) => [c.type, c.depth, c.gasUsed, c.err])).toEqual([
      ["CALL", 2, 900, null],
      ["CREATE2", 3, 500, null],
      ["STATICCALL", 3, 77, "out of gas"],
    ]);
  });

  it("records keccak preimages and calls / EXTCODE* to addresses without code (precompiles exempt)", () => {
    const { pre } = assoc(SENDER);
    const t = runTracer((x) => {
      x.enter("CALL", PAYMASTER, SEL.validatePaymasterUserOp);
      x.step({ op: "KECCAK256", stack: [64n, 0n], mem: pre });
      x.step({ op: "KECCAK256", stack: [600n, 0n], mem: "0x00" }); // too large: skipped
      x.step({ op: "EXTCODESIZE", stack: [BigInt(OTHER)], codeLen: 0 });
      x.step({ op: "STATICCALL", stack: [0n, 0n, 0n, 0n, 0x100n, 5000n], codeLen: 0 }); // precompile 0x100? not in fake range
      x.step({ op: "STATICCALL", stack: [0n, 0n, 0n, 0n, 0x5n, 5000n], codeLen: 0 }); // precompile 0x05
      x.exit();
    });
    expect(t.keccak).toEqual([pre]);
    expect(t.segments[0]?.noCode.map((n) => [n.op, n.addr])).toEqual([
      ["EXTCODESIZE", OTHER],
      ["STATICCALL", "0x0000000000000000000000000000000000000100"],
    ]);
  });

  describe("OP-012 GAS data flow", () => {
    const misuse = (steps: FakeStep[]): number =>
      runTracer((x) => {
        x.enter("CALL", SENDER, SEL.validateUserOp);
        for (const s of steps) x.step(s);
        x.exit();
      }).segments[0]?.gasMisuse ?? -1;

    it("accepts GAS directly before CALL", () => {
      expect(
        misuse([
          { op: "GAS", stack: [1n, 2n, 3n, 4n, 5n, 6n] },
          { op: "CALL", stack: [1n, 2n, 3n, 4n, 5n, 6n, 99n] },
        ]),
      ).toBe(0);
    });

    it("accepts the via-IR sequence GAS PUSH1 SWAP5 PUSH0 SWAP2 CALL", () => {
      // stack before GAS has 4 items [a,b,c,d]; after GAS the gas value sits at index 4
      const s0 = [10n, 11n, 12n, 13n];
      expect(
        misuse([
          { op: "GAS", stack: s0 },
          { op: "PUSH1", stack: [...s0, 999n] },
          { op: "SWAP5", stack: [...s0, 999n, 32n] }, // swaps top (5) with index 0: gas value (4) untouched
          { op: "PUSH0", stack: [32n, 11n, 12n, 13n, 999n, 10n] },
          { op: "SWAP2", stack: [32n, 11n, 12n, 13n, 999n, 10n, 0n] }, // top (6) <-> index 4: gas value moves to top
          { op: "CALL", stack: [32n, 11n, 12n, 13n, 0n, 10n, 999n] },
        ]),
      ).toBe(0);
    });

    it("rejects arithmetic, comparison or storing of the GAS value", () => {
      expect(
        misuse([
          { op: "GAS", stack: [] },
          { op: "PUSH1", stack: [5n] },
          { op: "LT", stack: [5n, 1n] },
        ]),
      ).toBe(1);
      expect(
        misuse([
          { op: "GAS", stack: [7n] },
          { op: "ADD", stack: [7n, 5n] },
        ]),
      ).toBe(1);
      expect(
        misuse([
          { op: "GAS", stack: [0n] },
          { op: "PUSH1", stack: [0n, 5n] },
          { op: "SSTORE", stack: [0n, 5n, 1n] },
        ]),
      ).toBe(1);
    });

    it("rejects DUP of the GAS value and a value never consumed by a call within 32 steps", () => {
      expect(
        misuse([
          { op: "GAS", stack: [] },
          { op: "DUP1", stack: [5n] },
        ]),
      ).toBe(1);
      const pushes: FakeStep[] = Array.from({ length: 34 }, (_, i) => ({
        op: "PUSH1",
        stack: Array(1 + i).fill(0n) as bigint[],
      }));
      expect(misuse([{ op: "GAS", stack: [] }, ...pushes])).toBe(1);
    });

    it("accepts a GAS value that is popped, and one passed as gas to a CALL further up the stack", () => {
      expect(
        misuse([
          { op: "GAS", stack: [] },
          { op: "POP", stack: [1n] },
        ]),
      ).toBe(0);
    });

    it("rejects a GAS value consumed as a non-gas CALL argument", () => {
      // gas value at index 1 of a 7-item CALL frame: consumed as the 'out size' argument
      expect(
        misuse([
          { op: "GAS", stack: [0n] },
          ...[0, 1, 2, 3, 4].map((i) => ({ op: "PUSH1", stack: Array(2 + i).fill(0n) as bigint[] })),
          { op: "CALL", stack: Array(7).fill(0n) as bigint[] },
        ]),
      ).toBe(1);
    });

    it("reports where the misuse happened", () => {
      const t = runTracer((x) => {
        x.enter("CALL", SENDER, SEL.validateUserOp);
        x.step({ op: "GAS", stack: [] });
        x.step({ op: "ISZERO", stack: [5n], pc: 42, addr: OTHER });
        x.exit();
      });
      expect(t.segments[0]?.gasMisuseAt).toEqual([{ addr: OTHER, pc: 42, next: "ISZERO" }]);
    });
  });
});

// ------------------------------------------------------------------ rules

describe("ERC-7562 rules", () => {
  it("passes a clean validation", () => {
    expect(checkRules(trace([accountSeg(), paymasterSeg()]), ctx())).toEqual([]);
  });

  it.each([
    "TIMESTAMP",
    "NUMBER",
    "GASPRICE",
    "ORIGIN",
    "BLOCKHASH",
    "COINBASE",
    "BASEFEE",
    "PREVRANDAO",
    "SELFDESTRUCT",
  ])("OP-011 bans %s", (opcode) => {
    const v = checkRules(trace([accountSeg({ ops: { [opcode]: 1 } })]), ctx());
    expect(rules(v)).toEqual(["OP-011"]);
    expect(v[0]?.code).toBe(-32502);
  });

  it("OP-080 BALANCE / SELFBALANCE only for staked entities", () => {
    expect(rules(checkRules(trace([accountSeg({ ops: { BALANCE: 1 } })]), ctx()))).toEqual(["OP-080"]);
    expect(checkRules(trace([paymasterSeg({ ops: { SELFBALANCE: 1 } })]), ctx())).toEqual([]);
  });

  it("OP-012, OP-020, CREATE", () => {
    expect(rules(checkRules(trace([accountSeg({ gasMisuse: 1 })]), ctx()))).toEqual(["OP-012"]);
    expect(rules(checkRules(trace([accountSeg({ oog: true })]), ctx()))).toEqual(["OP-020"]);
    expect(rules(checkRules(trace([accountSeg({ ops: { CREATE: 1 } })]), ctx()))).toEqual(["OP-031"]);
  });

  it("OP-031 CREATE2 only once, by the factory, creating the sender", () => {
    const c = ctx({ factory: FACTORY, stakes: { account: unstaked, factory: staked, paymaster: staked } });
    expect(checkRules(trace([factorySeg({ create2: [SENDER], ops: { CREATE2: 1 } })]), c)).toEqual([]);
    expect(rules(checkRules(trace([factorySeg({ create2: [OTHER] })]), c))).toEqual(["OP-031"]);
    expect(rules(checkRules(trace([factorySeg({ create2: [SENDER, SENDER] })]), c))).toEqual(["OP-031"]);
    expect(rules(checkRules(trace([accountSeg({ create2: [SENDER] })]), c))).toEqual(["OP-031"]);
  });

  it("OP-041 no-code access, except the sender during deployment (OP-042)", () => {
    const c = ctx({ factory: FACTORY, stakes: { account: unstaked, factory: staked, paymaster: staked } });
    expect(checkRules(trace([factorySeg({ noCode: [{ op: "EXTCODESIZE", addr: SENDER }] })]), c)).toEqual([]);
    expect(rules(checkRules(trace([accountSeg({ noCode: [{ op: "CALL", addr: OTHER }] })]), c))).toEqual([
      "OP-041",
    ]);
  });

  it("OP-054 / OP-061: EntryPoint only via depositTo or plain value; value only to the EntryPoint", () => {
    const call = (to: Address, sel: string, value = "0") => ({
      type: "CALL",
      to,
      sel,
      value,
      depth: 2,
      gasUsed: 1,
      err: null,
    });
    expect(checkRules(trace([accountSeg({ calls: [call(EP, "0x", "de0b6b3a7640000")] })]), ctx())).toEqual(
      [],
    );
    expect(checkRules(trace([accountSeg({ calls: [call(EP, SEL.depositTo, "1")] })]), ctx())).toEqual([]);
    expect(rules(checkRules(trace([accountSeg({ calls: [call(EP, "0x35567e1a")] })]), ctx()))).toEqual([
      "OP-054",
    ]);
    expect(rules(checkRules(trace([accountSeg({ calls: [call(OTHER, "0x", "1")] })]), ctx()))).toEqual([
      "OP-061",
    ]);
    // DELEGATECALL carries the parent's value: not a value transfer
    expect(
      checkRules(
        trace([accountSeg({ calls: [{ ...call(OTHER, "0x12345678", "1"), type: "DELEGATECALL" }] })]),
        ctx(),
      ),
    ).toEqual([]);
  });

  describe("storage", () => {
    it("STO-010 the sender's own storage is always allowed", () => {
      expect(checkRules(trace([paymasterSeg({ storage: { [SENDER]: { "0x1": "rw" } } })]), ctx())).toEqual(
        [],
      );
    });

    it("STO-021 storage associated with the sender in another contract", () => {
      const a = assoc(SENDER);
      const slot = numberToHex(a.slot + 3n);
      expect(
        checkRules(trace([accountSeg({ storage: { [OTHER]: { [slot]: "rw" } } })], [a.pre]), ctx()),
      ).toEqual([]);
      const far = numberToHex(a.slot + 200n); // outside the associated range
      expect(
        rules(checkRules(trace([accountSeg({ storage: { [OTHER]: { [far]: "w" } } })], [a.pre]), ctx())),
      ).toEqual(["STO-021"]);
    });

    it("STO-022 sender-associated storage during deployment needs a staked factory", () => {
      const a = assoc(SENDER);
      const s = trace([accountSeg({ storage: { [OTHER]: { [numberToHex(a.slot)]: "w" } } })], [a.pre]);
      expect(
        checkRules(s, ctx({ factory: FACTORY, stakes: { account: unstaked, factory: staked } })),
      ).toEqual([]);
      expect(
        rules(checkRules(s, ctx({ factory: FACTORY, stakes: { account: unstaked, factory: unstaked } }))),
      ).toEqual(["STO-022"]);
    });

    it("STO-031 an entity's own storage needs stake", () => {
      const s = trace([paymasterSeg({ storage: { [PAYMASTER]: { "0x0": "rw" } } })]);
      expect(checkRules(s, ctx())).toEqual([]);
      const v = checkRules(s, ctx({ stakes: { account: unstaked, paymaster: unstaked } }));
      expect(rules(v)).toEqual(["STO-031"]);
      expect(v[0]?.code).toBe(-32505);
    });

    it("STO-032 / STO-033 staked entities: associated storage elsewhere, and read-only access", () => {
      const a = assoc(PAYMASTER);
      const write = trace([paymasterSeg({ storage: { [OTHER]: { [numberToHex(a.slot)]: "w" } } })], [a.pre]);
      expect(checkRules(write, ctx())).toEqual([]);
      expect(rules(checkRules(write, ctx({ stakes: { paymaster: unstaked } })))).toEqual(["STO-032"]);
      const read = trace([paymasterSeg({ storage: { [OTHER]: { "0x99": "r" } } })]);
      expect(checkRules(read, ctx())).toEqual([]);
      expect(rules(checkRules(read, ctx({ stakes: { paymaster: unstaked } })))).toEqual(["STO-021"]);
      const otherWrite = trace([paymasterSeg({ storage: { [OTHER]: { "0x99": "rw" } } })]);
      expect(rules(checkRules(otherWrite, ctx()))).toEqual(["STO-021"]);
    });

    it("transient storage follows the same rules", () => {
      const s = trace([accountSeg({ storage: { [OTHER]: { "t:0x5": "w" } } })]);
      expect(rules(checkRules(s, ctx()))).toEqual(["STO-021"]);
    });
  });

  it("EREP-050 a context needs a staked paymaster", () => {
    expect(checkRules(trace([paymasterSeg()]), ctx({ paymasterContextLength: 64 }))).toEqual([]);
    const v = checkRules(
      trace([paymasterSeg()]),
      ctx({ paymasterContextLength: 64, stakes: { paymaster: unstaked } }),
    );
    expect(rules(v)).toEqual(["EREP-050"]);
  });

  it("ignores segments that are not entity calls (EntryPoint helpers)", () => {
    expect(checkRules(trace([seg({ to: EP, sel: "0x957122ab", ops: { TIMESTAMP: 1 } })]), ctx())).toEqual([]);
  });

  it("associatedSlots keeps only address-prefixed preimages", () => {
    const a = assoc(SENDER);
    const m = associatedSlots([a.pre, `0x${"ff".repeat(64)}`, "0x1234"]);
    expect([...m.keys()]).toEqual([SENDER]);
    expect(m.get(SENDER)).toEqual([a.slot]);
  });

  it("selector constants match their signatures", () => {
    const tuple = "(address,uint256,bytes,bytes,bytes32,uint256,bytes32,bytes,bytes)";
    expect(SEL.createSender).toBe(toFunctionSelector("createSender(bytes)"));
    expect(SEL.validateUserOp).toBe(toFunctionSelector(`validateUserOp(${tuple},bytes32,uint256)`));
    expect(SEL.validatePaymasterUserOp).toBe(
      toFunctionSelector(`validatePaymasterUserOp(${tuple},bytes32,uint256)`),
    );
    expect(SEL.depositTo).toBe(toFunctionSelector("depositTo(address)"));
    expect(INNER_HANDLE_OP_SELECTOR).toBe("0x0042dc53");
  });
});

// ------------------------------------------------------------------ gas

describe("gas", () => {
  it("preVerificationGas: calldata cost + fixed + per-op + per-word, independent of the op's own value", () => {
    const a = calcPreVerificationGas(op({ preVerificationGas: 1n }));
    const b = calcPreVerificationGas(op({ preVerificationGas: 999_999n }));
    expect(a).toBe(b);
    expect(a).toBeGreaterThan(21_000n + 18_300n);
    // one more non-zero signature byte costs at least 16 gas
    expect(calcPreVerificationGas(op({ signature: `0x${"11".repeat(86)}` }))).toBeGreaterThan(a);
  });

  const exec = (gasUsed: number, err: string | null = null) => ({
    type: "CALL",
    to: SENDER,
    sel: "0x8dd7712f",
    value: "0",
    depth: 2,
    gasUsed,
    err,
    ...(err === null ? {} : { out: "0x08c379a0" }),
  });

  it("derives limits from the simulateHandleOp trace", () => {
    const pmOp = op({
      paymaster: PAYMASTER,
      paymasterVerificationGasLimit: 1n,
      paymasterPostOpGasLimit: 1n,
      paymasterData: "0x",
    });
    const g = gasFromTrace(
      pmOp,
      trace([
        factorySeg({ gasUsed: 200_000 }),
        accountSeg({ gasUsed: 50_000 }),
        paymasterSeg({ gasUsed: 30_000 }),
        seg({
          to: EP,
          sel: INNER_HANDLE_OP_SELECTOR,
          calls: [exec(63_000), { ...exec(20_000), to: PAYMASTER, sel: POST_OP_SELECTOR }],
        }),
      ]),
      EP,
    );
    expect(g.verificationGasLimit).toBe(320_000n); // (200k + 50k) * 1.2 + 20k
    expect(g.callGasLimit).toBe(70_400n); // 63k * 64/63 * 1.1
    expect(g.paymasterVerificationGasLimit).toBe(46_000n);
    expect(g.paymasterPostOpGasLimit).toBe(29_000n);
  });

  it("reports an execution revert with its data", () => {
    const run = () =>
      gasFromTrace(
        op(),
        trace([
          accountSeg(),
          seg({ to: EP, sel: INNER_HANDLE_OP_SELECTOR, calls: [exec(5000, "execution reverted")] }),
        ]),
        EP,
      );
    expect(run).toThrow(ExecutionReverted);
    try {
      run();
    } catch (e) {
      expect((e as ExecutionReverted).revertData).toBe("0x08c379a0");
    }
  });

  it("no execution call (empty callData) needs no call gas; no paymaster fields without a paymaster", () => {
    const g = gasFromTrace(op({ callData: "0x" }), trace([accountSeg({ gasUsed: 10_000 })]), EP);
    expect(g.callGasLimit).toBe(0n);
    expect(g.paymasterVerificationGasLimit).toBeUndefined();
  });
});

// ------------------------------------------------------------------ EntryPoint helpers

describe("EntryPoint simulation helpers", () => {
  it("loads the vendored simulations artifact and checks its hash", () => {
    const art = loadSimulations();
    expect(keccak256(art.runtime)).toBe(art.keccak256);
    expect(art.abi.map((x) => ("name" in x ? x.name : ""))).toEqual([
      "simulateHandleOp",
      "simulateValidation",
    ]);
  });

  it("decodes FailedOp, FailedOpWithRevert, Error(string) and unknown reverts", () => {
    const f = decodeRevert(
      encodeErrorResult({
        abi: entryPoint07Abi,
        errorName: "FailedOp",
        args: [2n, "AA21 didn't pay prefund"],
      }),
    );
    expect([f.reason, f.opIndex]).toEqual(["AA21 didn't pay prefund", 2]);
    const w = decodeRevert(
      encodeErrorResult({
        abi: entryPoint07Abi,
        errorName: "FailedOpWithRevert",
        args: [0n, "AA33 reverted", "0x1234"],
      }),
    );
    expect([w.reason, w.opIndex, w.inner]).toEqual(["AA33 reverted", 0, "0x1234"]);
    const e = decodeRevert(
      encodeErrorResult({
        abi: [{ type: "error", name: "Error", inputs: [{ type: "string" }] }],
        errorName: "Error",
        args: ["AA20 account not deployed"],
      }),
    );
    expect(e.reason).toBe("AA20 account not deployed");
    expect(decodeRevert("0xdeadbeef").reason).toBe("reverted (0xdeadbeef)");
  });

  it("parses validation data", () => {
    const vd = (5n << 208n) | (1000n << 160n) | 1n;
    expect(parseValidationData(vd)).toEqual({
      aggregator: "0x0000000000000000000000000000000000000001",
      validAfter: 5n,
      validUntil: 1000n,
    });
  });

  it("finds revert data in nested error causes", () => {
    expect(revertDataOf({ cause: { cause: { data: "0x12345678aa" } } })).toBe("0x12345678aa");
    expect(revertDataOf({ data: { data: "0xabcdef0123" } })).toBe("0xabcdef0123");
    expect(revertDataOf(new Error("x"))).toBeUndefined();
  });
});

// ------------------------------------------------------------------ reputation + mempool

function validated(p: Partial<UserOp> = {}, flags: Partial<ValidatedOp> = {}): ValidatedOp {
  const o = op(p);
  return {
    op: o,
    entities: { sender: o.sender, factory: o.factory, paymaster: o.paymaster },
    result: {
      returnInfo: {
        preOpGas: 0n,
        prefund: 0n,
        accountValidationData: 0n,
        paymasterValidationData: 0n,
        paymasterContext: "0x",
      },
      senderInfo: unstaked,
      factoryInfo: unstaked,
      paymasterInfo: unstaked,
      aggregator: "0x0000000000000000000000000000000000000000",
    },
    accessedAddresses: new Set(),
    stakedSender: false,
    stakedFactory: false,
    stakedPaymaster: false,
    validUntil: 0n,
    ...flags,
  };
}
const H = (n: number): Hex => pad(numberToHex(n), { size: 32 });
const limits = { maxOps: 100, maxOpsPerUnstakedSender: 2, maxOpsPerUnstakedEntity: 3 };

describe("reputation", () => {
  it("throttles and bans by inclusion rate (opsSeen / 10 vs opsIncluded + slack)", () => {
    const r = new Reputation();
    const see = (n: number) => {
      for (let i = 0; i < n; i++) r.seen(PAYMASTER);
    };
    see(100); // 10 > 0 + 10? no
    expect(r.status(PAYMASTER)).toBe("ok");
    see(10); // 11 > 10
    expect(r.status(PAYMASTER)).toBe("throttled");
    r.included(PAYMASTER); // 11 > 11? no
    expect(r.status(PAYMASTER)).toBe("ok");
    see(500); // 61 > 1 + 50
    expect(r.status(PAYMASTER)).toBe("banned");
    expect(REPUTATION.BAN_SLACK).toBe(50);
  });

  it("bans crashed entities at once, decays to nothing, honours the whitelist", () => {
    const r = new Reputation();
    r.crashed(FACTORY);
    expect(r.status(FACTORY)).toBe("banned");
    for (let i = 0; i < 200; i++) r.decay();
    expect(r.status(FACTORY)).toBe("ok");
    expect(r.dump()).toEqual([]);
    const w = new Reputation([FACTORY]);
    w.crashed(FACTORY);
    expect(w.status(FACTORY)).toBe("ok");
  });
});

describe("mempool", () => {
  it("replaces only with both fees bumped by >= 10%", () => {
    const m = new Mempool(limits, new Reputation());
    m.add(H(1), validated());
    expect(() =>
      m.add(H(2), validated({ maxFeePerGas: 2_100_000_000n, maxPriorityFeePerGas: 1_100_000_000n })),
    ).toThrow(/replacement underpriced/);
    expect(
      m.add(H(3), validated({ maxFeePerGas: 2_200_000_000n, maxPriorityFeePerGas: 1_100_000_000n })),
    ).toEqual({
      replaced: H(1),
    });
    expect(m.size).toBe(1);
    expect(m.get(H(1))).toBeUndefined();
    expect(m.get(H(3))?.v.op.maxFeePerGas).toBe(2_200_000_000n);
  });

  it("limits unstaked senders and entities, not staked ones", () => {
    const m = new Mempool(limits, new Reputation());
    m.add(H(1), validated({ nonce: 0n }));
    m.add(H(2), validated({ nonce: 1n }));
    expect(() => m.add(H(3), validated({ nonce: 2n }))).toThrow(/unstaked limit/);
    m.add(H(4), validated({ nonce: 2n }, { stakedSender: true }));
    const pm = {
      paymaster: PAYMASTER,
      paymasterVerificationGasLimit: 1n,
      paymasterPostOpGasLimit: 1n,
      paymasterData: "0x" as Hex,
    };
    const n = new Mempool(limits, new Reputation());
    for (let i = 0; i < 3; i++)
      n.add(H(10 + i), validated({ ...pm, sender: pad(numberToHex(100 + i), { size: 20 }) }));
    expect(() => n.add(H(20), validated({ ...pm, sender: pad(numberToHex(200), { size: 20 }) }))).toThrow(
      /too many pending/,
    );
    n.add(
      H(21),
      validated({ ...pm, sender: pad(numberToHex(201), { size: 20 }) }, { stakedPaymaster: true }),
    );
  });

  it("rejects banned entities and sender / entity overlap between pending ops", () => {
    const rep = new Reputation();
    rep.crashed(PAYMASTER);
    const m = new Mempool(limits, rep);
    const pm = {
      paymaster: PAYMASTER,
      paymasterVerificationGasLimit: 1n,
      paymasterPostOpGasLimit: 1n,
      paymasterData: "0x" as Hex,
    };
    expect(() => m.add(H(1), validated(pm))).toThrow(/banned/);
    const n = new Mempool(limits, new Reputation());
    n.add(
      H(1),
      validated({
        sender: OTHER,
        paymaster: SENDER,
        paymasterVerificationGasLimit: 1n,
        paymasterPostOpGasLimit: 1n,
        paymasterData: "0x",
      }),
    );
    expect(() => n.add(H(2), validated())).toThrow(/sender is a factory or paymaster/);
    const k = new Mempool(limits, new Reputation());
    k.add(H(1), validated({ sender: PAYMASTER }));
    expect(() => k.add(H(2), validated(pm))).toThrow(/sender of a pending op/);
  });

  it("candidates: each sender's lowest nonce, highest priority fee first; full mempool", () => {
    const m = new Mempool({ ...limits, maxOps: 3 }, new Reputation());
    m.add(H(1), validated({ nonce: 1n }), 1);
    m.add(H(2), validated({ nonce: 0n }), 2);
    m.add(H(3), validated({ sender: OTHER, maxPriorityFeePerGas: 1_500_000_000n }), 3);
    expect(m.candidates().map((e) => e.hash)).toEqual([H(3), H(2)]);
    expect(() => m.add(H(4), validated({ sender: FACTORY }))).toThrow(/mempool full/);
    m.remove(H(3));
    m.clear();
    expect(m.size).toBe(0);
  });
});

// ------------------------------------------------------------------ lookup

describe("lookup", () => {
  it("unpackUserOp inverts toPackedUserOperation", () => {
    const full = op({
      factory: FACTORY,
      factoryData: "0xabcd",
      paymaster: PAYMASTER,
      paymasterVerificationGasLimit: 77_000n,
      paymasterPostOpGasLimit: 55_000n,
      paymasterData: "0x0102",
    });
    expect(unpackUserOp(toPackedUserOperation(full))).toEqual(full);
    expect(unpackUserOp(toPackedUserOperation(op()))).toEqual(op());
  });

  it("opLogs returns the logs between the previous op's event and this op's event", () => {
    const evt = (hash: Hex) => ({
      address: EP,
      data: encodeAbiParameters(
        [{ type: "uint256" }, { type: "bool" }, { type: "uint256" }, { type: "uint256" }],
        [0n, true, 1n, 1n],
      ),
      topics: [
        "0x49628fd1471006c1482da88028e9ce4dbb080b815c9b0344d39e5a8e6ec1419f",
        hash,
        pad(SENDER),
        pad(PAYMASTER),
      ] as [Hex, ...Hex[]],
    });
    const other = (n: number) => ({
      address: OTHER,
      data: numberToHex(n, { size: 32 }),
      topics: [H(999)] as [Hex],
    });
    const logs = [other(1), evt(H(1)), other(2), other(3), evt(H(2))] as never[];
    const r = opLogs(logs, H(2), EP);
    expect((r.own as { data: Hex }[]).map((l) => l.data)).toEqual([
      numberToHex(2, { size: 32 }),
      numberToHex(3, { size: 32 }),
    ]);
    expect(opLogs(logs, H(7), EP).own).toEqual([]);
  });
});

// ------------------------------------------------------------------ config, RPC plumbing, metrics

describe("config", () => {
  const base = {
    BUNDLER_RPC_URL: "http://127.0.0.1:18545",
    BUNDLER_EXECUTOR_KEY: `0x${"ab".repeat(32)}`,
    BUNDLER_REDIS_URL: "redis://127.0.0.1:16380/9",
  };
  it("defaults: Anvil, canonical EntryPoint, safe mode on, debug off", () => {
    const c = loadBundlerConfig(base);
    expect([c.chainId, c.entryPoint, c.safeMode, c.debugMethods, c.port]).toEqual([
      31337,
      "0x0000000071727De22E5E9d8BAf0edAc6f37da032",
      true,
      false,
      14337,
    ]);
  });
  it.each([
    [{ BUNDLER_CHAIN_ID: "1" }, /not allowed/],
    [{ BUNDLER_CHAIN_ID: "84532" }, /not allowed/],
    [{ BUNDLER_ENTRYPOINT: OTHER }, /canonical/],
    [{ BUNDLER_EXECUTOR_KEY: "0x1234" }, /32-byte/],
    [{ BUNDLER_UNSAFE: "yes" }, /true or false/],
    [{ BUNDLER_MAX_BUNDLE_GAS: "-1" }, /non-negative/],
    [{ BUNDLER_PORT: "70000" }, /integer in/],
    [{ BUNDLER_BENEFICIARY: "nope" }, /not an address/],
  ])("rejects %j", (patch, re) => {
    expect(() => loadBundlerConfig({ ...base, ...patch })).toThrow(re);
  });
  it("requires an RPC URL and key", () => {
    expect(() => loadBundlerConfig({ BUNDLER_EXECUTOR_KEY: base.BUNDLER_EXECUTOR_KEY })).toThrow(
      /BUNDLER_RPC_URL/,
    );
  });
});

describe("JSON-RPC plumbing", () => {
  const log = () => undefined;
  it("dispatches, maps RpcError with data, hides internal errors, rejects unknown methods", async () => {
    const methods = {
      ok: () => Promise.resolve(5),
      fail: () => Promise.reject(new RpcError(-32502, "nope", { violations: [] })),
      boom: () => Promise.reject(new Error("secret detail")),
    };
    expect(await dispatch({ jsonrpc: "2.0", id: 1, method: "ok", params: [] }, { methods, log })).toEqual({
      jsonrpc: "2.0",
      id: 1,
      result: 5,
    });
    expect(await dispatch({ jsonrpc: "2.0", id: 2, method: "fail" }, { methods, log })).toEqual({
      jsonrpc: "2.0",
      id: 2,
      error: { code: -32502, message: "nope", data: { violations: [] } },
    });
    expect(await dispatch({ jsonrpc: "2.0", id: 3, method: "boom", params: [] }, { methods, log })).toEqual({
      jsonrpc: "2.0",
      id: 3,
      error: { code: -32603, message: "internal error" },
    });
    expect(
      await dispatch({ jsonrpc: "2.0", id: 4, method: "toString", params: [] }, { methods, log }),
    ).toMatchObject({
      error: { code: -32601 },
    });
  });

  it("rate limiter: sliding minute per remote", () => {
    const l = new RemoteRateLimiter(2);
    l.take("a", 0);
    l.take("a", 1);
    expect(() => {
      l.take("a", 2);
    }).toThrow(/rate limit/);
    l.take("b", 2);
    l.take("a", 60_001);
  });

  it("parses paymaster fields all-or-none for the bundler", () => {
    const raw = {
      sender: SENDER,
      nonce: "0x0",
      callData: "0x",
      callGasLimit: "0x1",
      verificationGasLimit: "0x1",
      preVerificationGas: "0x1",
      maxFeePerGas: "0x1",
      maxPriorityFeePerGas: "0x1",
      signature: "0x",
    };
    expect(
      parseRpcUserOp(
        {
          ...raw,
          paymaster: PAYMASTER,
          paymasterVerificationGasLimit: "0x5",
          paymasterPostOpGasLimit: "0x6",
        },
        true,
      ),
    ).toMatchObject({
      paymaster: "0x3333333333333333333333333333333333333333",
      paymasterVerificationGasLimit: 5n,
      paymasterPostOpGasLimit: 6n,
      paymasterData: "0x",
    });
    expect(() => parseRpcUserOp({ ...raw, paymasterData: "0x12" }, true)).toThrow(/without paymaster/);
    expect(parseRpcUserOp({ ...raw, paymaster: PAYMASTER }, false).paymaster).toBeUndefined();
  });
});

describe("metrics", () => {
  it("renders Prometheus text with escaped labels and histogram buckets", () => {
    const r = new Registry();
    const c = r.counter("x_total", "x");
    c.inc({ code: '-325"02' });
    c.inc({ code: '-325"02' }, 2);
    const h = r.histogram("lat", "l", [1, 5]);
    h.observe(0.5);
    h.observe(3);
    r.gauge("g", "g").set(7);
    const text = r.render();
    expect(text).toContain('x_total{code="-325\\"02"} 3');
    expect(text).toContain('lat_bucket{le="1"} 1');
    expect(text).toContain('lat_bucket{le="5"} 2');
    expect(text).toContain('lat_bucket{le="+Inf"} 2');
    expect(text).toContain("lat_sum 3.5");
    expect(text).toContain("g 7");
    expect(c.get({ code: '-325"02' })).toBe(3);
  });
});
