/** English message catalog (DESIGN_SYSTEM.md section 9: plain words, name the decider, say what to do next). */
export const messages = {
  appName: "AgentRail Console",
  nav: { approvals: "Approvals", owner: "Owner passkey" },
  approvals: {
    title: "Approvals",
    subtitle: "Payments your agents want to make above their approval limit. Nothing moves until you decide.",
    empty: "No payments are waiting for you.",
    emptyHint: "When an agent needs approval, the request shows up here within a couple of seconds.",
    needsApproval: "Needs your approval",
    approve: "Approve with passkey",
    deny: "Deny",
    signing: "Waiting for your passkey…",
    sending: "Sending…",
    approved:
      "Approved. Signed by you (passkey). The agent can now pay; the payment is checked again on-chain.",
    denied: "Denied. The agent will not make this payment.",
    pays: "pays",
    to: "to",
    for: "for",
    agent: "Agent key",
    account: "Account",
    network: "Network",
    expires: "Time left",
    intent: "Payment hash",
    ownerOnly: "Only the account owner's passkey can approve this payment.",
    operatorOk: "This agent also accepts an operator's approval; the console always asks for your passkey.",
    unknownAsset: "unknown token",
  },
  refusals: {
    intent_mismatch: "Not signed: the request's details don't match its payment hash.",
    wrong_chain: "Not signed: this request is for a different network than the console is connected to.",
    not_an_agentrail_account: "Not signed: the account could not be read as an AgentRail account.",
    account_paused: "Not signed: the account is paused (kill switch). Unpause it first.",
    expired: "This request has expired. The agent treated it as denied.",
  },
  errors: {
    cancelled: "The passkey prompt was closed. Nothing was signed.",
    unsupported:
      "This browser can't use passkeys here. Use Chrome, Safari, Edge or Firefox on localhost or HTTPS.",
    not_p256: "This passkey doesn't use the P-256 (ES256) algorithm the account needs.",
    failed: "The passkey couldn't sign.",
    invalid_owner_signature: "Refused by the account: this passkey is not the account's owner.",
    owner_signature_required: "An approval needs the owner's passkey signature.",
    already_resolved: "This request was already answered (or timed out).",
    not_found: "This request no longer exists (answered or expired).",
    intent_mismatch: "Refused: the decision named a different payment.",
    signature_check_failed: "The account couldn't be asked right now. Try again.",
    signature_verification_unavailable: "The API can't check passkey signatures (no RPC configured).",
    api_unreachable: "The AgentRail API is not reachable.",
    operator_token_rejected: "The API rejected the console's operator token.",
    approvals_not_enabled: "Approvals are not enabled on the API (API_OPERATOR_TOKEN not set there).",
    rpc_unreachable: "The chain's RPC node is not reachable.",
    generic: "Something went wrong.",
  },
  owner: {
    title: "Owner passkey",
    subtitle:
      "Create a passkey on this device and make it the owner of your local demo account. Only public values leave the authenticator.",
    create: "Create passkey",
    creating: "Follow your browser's prompt…",
    created: "Passkey created on this device.",
    publicKey: "Public key",
    credential: "Credential id",
    nextStep:
      "Make it the owner of the local demo account (Anvil only; the current demo owner signs the change):",
    check: "Check owner",
    checkLabel: "Account address",
    isOwner: "This passkey is the account's owner.",
    notOwner: "This passkey is not the account's owner yet.",
    copy: "Copy",
    copied: "Copied",
  },
} as const;

export type ErrorCode = keyof typeof messages.errors;

export function errorMessage(code: string): string {
  return code in messages.errors
    ? messages.errors[code as ErrorCode]
    : `${messages.errors.generic} (${code})`;
}
