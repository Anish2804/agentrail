import { entryPoint07Address, getUserOperationHash, type UserOperation } from "viem/account-abstraction";
import { concat, keccak256, pad, toHex, type Address, type Hex } from "viem";

/** ERC-4337 v0.7 UserOperation (unpacked, viem's shape). */
export type UserOp = UserOperation<"0.7">;

export const ENTRYPOINT_V07: Address = entryPoint07Address;

/** userOpHash as computed by EntryPoint v0.7 `getUserOpHash` (binds chain id and EntryPoint). */
export function userOpHash(op: UserOp, chainId: number, entryPoint: Address = ENTRYPOINT_V07): Hex {
  return getUserOperationHash({
    userOperation: op,
    entryPointAddress: entryPoint,
    entryPointVersion: "0.7",
    chainId,
  });
}

/** `initCode` of the packed op (factory || factoryData, or empty). */
export function initCodeOf(op: Pick<UserOp, "factory" | "factoryData">): Hex {
  return op.factory !== undefined ? concat([op.factory, op.factoryData ?? "0x"]) : "0x";
}

/** Packed `accountGasLimits`: verificationGasLimit (16) || callGasLimit (16). */
export function accountGasLimitsOf(op: Pick<UserOp, "verificationGasLimit" | "callGasLimit">): Hex {
  return concat([
    pad(toHex(op.verificationGasLimit), { size: 16 }),
    pad(toHex(op.callGasLimit), { size: 16 }),
  ]);
}

/** Packed `gasFees`: maxPriorityFeePerGas (16) || maxFeePerGas (16). */
export function gasFeesOf(op: Pick<UserOp, "maxPriorityFeePerGas" | "maxFeePerGas">): Hex {
  return concat([
    pad(toHex(op.maxPriorityFeePerGas), { size: 16 }),
    pad(toHex(op.maxFeePerGas), { size: 16 }),
  ]);
}

/** EntryPoint `maxCost` (requiredPrefund) of an op: every gas limit times maxFeePerGas. */
export function maxCostOf(op: UserOp): bigint {
  const gas =
    op.verificationGasLimit +
    op.callGasLimit +
    op.preVerificationGas +
    (op.paymasterVerificationGasLimit ?? 0n) +
    (op.paymasterPostOpGasLimit ?? 0n);
  return gas * op.maxFeePerGas;
}

export function hashInitCode(op: Pick<UserOp, "factory" | "factoryData">): Hex {
  return keccak256(initCodeOf(op));
}
