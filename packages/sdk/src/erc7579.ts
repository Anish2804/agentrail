import {
  concat,
  encodeAbiParameters,
  encodeFunctionData,
  encodePacked,
  toFunctionSelector,
  type Address,
  type Hex,
} from "viem";
import { agentAccountAbi } from "./generated/abis.js";

/** ERC-7579 mode: call type single (0x00), exec type default, no selector/payload. */
export const MODE_SINGLE: Hex = `0x${"00".repeat(32)}`;
/** ERC-7579 mode: call type batch (0x01), exec type default. */
export const MODE_BATCH: Hex = `0x01${"00".repeat(31)}`;

export interface Call {
  readonly to: Address;
  readonly value?: bigint;
  readonly data?: Hex;
}

/** ERC-7579 single execution calldata: `target (20) || value (32) || callData`. */
export function encodeSingle(call: Call): Hex {
  return encodePacked(["address", "uint256", "bytes"], [call.to, call.value ?? 0n, call.data ?? "0x"]);
}

/** ERC-7579 batch execution calldata: `abi.encode(Execution[])`. */
export function encodeBatch(calls: readonly Call[]): Hex {
  return encodeAbiParameters(
    [
      {
        type: "tuple[]",
        components: [
          { name: "target", type: "address" },
          { name: "value", type: "uint256" },
          { name: "callData", type: "bytes" },
        ],
      },
    ],
    [calls.map((c) => ({ target: c.to, value: c.value ?? 0n, callData: c.data ?? "0x" }))],
  );
}

/** `AgentAccount.execute(mode, executionCalldata)`: single mode for one call, batch otherwise. */
export function encodeExecute(calls: readonly Call[]): Hex {
  const [first] = calls;
  if (first === undefined) throw new Error("encodeExecute: at least one call");
  const single = calls.length === 1;
  return encodeFunctionData({
    abi: agentAccountAbi,
    functionName: "execute",
    args: [single ? MODE_SINGLE : MODE_BATCH, single ? encodeSingle(first) : encodeBatch(calls)],
  });
}

export const EXECUTE_USER_OP_SELECTOR: Hex = toFunctionSelector(
  "executeUserOp((address,uint256,bytes,bytes,bytes32,uint256,bytes32,bytes,bytes),bytes32)",
);

/**
 * UserOp callData for session-key (agent) ops: `executeUserOp.selector || execute(mode, data)` (ADR-026). EntryPoint
 * v0.7 then calls `executeUserOp(userOp, userOpHash)`, which runs the session validator's execution guard first.
 */
export function encodeSessionCallData(calls: readonly Call[]): Hex {
  return concat([EXECUTE_USER_OP_SELECTOR, encodeExecute(calls)]);
}
