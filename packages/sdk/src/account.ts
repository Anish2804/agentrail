import { encodeFunctionData, type Address, type Hex, type PublicClient } from "viem";
import { agentAccountFactoryAbi } from "./generated/abis.js";

/** Counterfactual AgentAccount address for an owner (passkey init data) and salt, from the factory (CREATE2). */
export async function getCounterfactualAddress(
  client: PublicClient,
  factory: Address,
  ownerInitData: Hex,
  salt: bigint,
): Promise<Address> {
  return client.readContract({
    address: factory,
    abi: agentAccountFactoryAbi,
    functionName: "getAddress",
    args: [ownerInitData, salt],
  });
}

/** UserOp `factoryData` that deploys the account in the op's validation phase (initCode = factory || factoryData). */
export function encodeCreateAccount(ownerInitData: Hex, salt: bigint): Hex {
  return encodeFunctionData({
    abi: agentAccountFactoryAbi,
    functionName: "createAccount",
    args: [ownerInitData, salt],
  });
}
