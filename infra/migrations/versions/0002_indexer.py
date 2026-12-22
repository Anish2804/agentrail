"""Indexer (Phase 8a, ADR-050): blocks, events and rollbacks are the only state; read models are views.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"

TABLES = """
CREATE SEQUENCE idx_seq;

CREATE TABLE idx_state (
    chain_id     bigint PRIMARY KEY,
    genesis      text   NOT NULL,
    sources      text   NOT NULL,
    start_block  bigint NOT NULL,
    tip_number   bigint NOT NULL,          -- last indexed block; start_block - 1 before the first
    tip_hash     text   NOT NULL,          -- '' before the first
    tip_time     bigint NOT NULL,
    head_number  bigint NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE idx_blocks (
    chain_id     bigint NOT NULL,
    number       bigint NOT NULL,
    hash         text   NOT NULL,
    parent_hash  text   NOT NULL,
    timestamp    bigint NOT NULL,
    PRIMARY KEY (chain_id, number)
);

CREATE TABLE idx_events (
    seq          bigint PRIMARY KEY DEFAULT nextval('idx_seq'),
    chain_id     bigint NOT NULL,
    block_number bigint NOT NULL,
    block_hash   text   NOT NULL,
    block_time   bigint NOT NULL,
    tx_hash      text   NOT NULL,
    log_index    integer NOT NULL,
    address      text   NOT NULL,
    contract     text   NOT NULL,
    name         text   NOT NULL,
    parties      text[] NOT NULL,          -- indexed addresses, and the account for its own events
    job_id       numeric(78, 0),
    args         jsonb  NOT NULL,
    UNIQUE (chain_id, block_number, log_index)
);
CREATE INDEX idx_events_parties ON idx_events USING gin (parties);
CREATE INDEX idx_events_name ON idx_events (chain_id, contract, name, seq);
CREATE INDEX idx_events_address ON idx_events (chain_id, address, name, seq);
CREATE INDEX idx_events_job ON idx_events (chain_id, address, job_id, seq) WHERE job_id IS NOT NULL;

CREATE TABLE idx_rollbacks (
    seq          bigint PRIMARY KEY DEFAULT nextval('idx_seq'),
    chain_id     bigint NOT NULL,
    to_block     bigint NOT NULL,          -- events above this block were removed
    from_block   bigint NOT NULL,
    events       integer NOT NULL,
    reason       text   NOT NULL CHECK (reason IN ('reorg', 'reset', 'sources')),
    at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_rollbacks_chain ON idx_rollbacks (chain_id, seq);
"""

JOBS = """
CREATE VIEW idx_jobs AS
SELECT c.chain_id, c.seq, c.address AS marketplace, c.job_id,
       c.args->>'buyer' AS buyer, c.args->>'provider' AS provider,
       c.args->>'modelId' AS model_id, c.args->>'inputHash' AS input_hash,
       (c.args->>'price')::numeric AS price, (c.args->>'collateral')::numeric AS collateral,
       (c.args->>'deadline')::bigint AS deadline,
       CASE l.name WHEN 'JobCreated' THEN 'created' WHEN 'ReceiptSubmitted' THEN 'submitted'
                   WHEN 'Challenged' THEN 'challenged' WHEN 'JobFinalized' THEN 'finalized'
                   WHEN 'JobReclaimed' THEN 'reclaimed' WHEN 'ProviderSlashed' THEN 'slashed' END AS status,
       r.args->>'outputHash' AS output_hash, (r.args->>'finalizeAfter')::bigint AS finalize_after,
       f.args->>'providerAmount' AS provider_amount, f.args->>'fee' AS fee,
       h.args->>'challenger' AS challenger, h.args->>'bond' AS bond,
       (h.args->>'verdictDeadline')::bigint AS verdict_deadline,
       s.args->>'amount' AS slashed_amount,
       c.tx_hash AS created_tx, c.block_time AS created_at, l.tx_hash AS last_tx, l.block_time AS updated_at
FROM idx_events c
JOIN LATERAL (
    SELECT e.name, e.tx_hash, e.block_time FROM idx_events e
    WHERE e.chain_id = c.chain_id AND e.address = c.address AND e.job_id = c.job_id
      AND e.name IN ('JobCreated', 'ReceiptSubmitted', 'Challenged', 'JobFinalized', 'JobReclaimed',
                     'ProviderSlashed')
    ORDER BY e.seq DESC LIMIT 1) l ON true
LEFT JOIN idx_events r ON r.chain_id = c.chain_id AND r.address = c.address AND r.job_id = c.job_id
    AND r.name = 'ReceiptSubmitted'
LEFT JOIN idx_events f ON f.chain_id = c.chain_id AND f.address = c.address AND f.job_id = c.job_id
    AND f.name = 'JobFinalized'
LEFT JOIN idx_events h ON h.chain_id = c.chain_id AND h.address = c.address AND h.job_id = c.job_id
    AND h.name = 'Challenged'
LEFT JOIN idx_events s ON s.chain_id = c.chain_id AND s.address = c.address AND s.job_id = c.job_id
    AND s.name = 'ProviderSlashed'
WHERE c.contract = 'ComputeMarketplace' AND c.name = 'JobCreated';
"""

PROVIDERS = """
CREATE VIEW idx_providers AS
SELECT p.chain_id, p.seq, p.address AS marketplace, p.args->>'provider' AS provider,
       g.args->>'signer' AS signer,
       COALESCE((a.args->>'active')::boolean, true) AS active,
       j.jobs, j.finalized, j.slashed, j.reclaimed, j.earned, j.slashed_amount, p.block_time AS registered_at
FROM idx_events p
JOIN LATERAL (
    SELECT e.args FROM idx_events e
    WHERE e.chain_id = p.chain_id AND e.address = p.address AND e.name IN ('ProviderRegistered', 'SignerSet')
      AND e.parties @> ARRAY[p.args->>'provider'] ORDER BY e.seq DESC LIMIT 1) g ON true
LEFT JOIN LATERAL (
    SELECT e.args FROM idx_events e
    WHERE e.chain_id = p.chain_id AND e.address = p.address AND e.name = 'ActiveSet' AND e.seq > p.seq
      AND e.parties @> ARRAY[p.args->>'provider'] ORDER BY e.seq DESC LIMIT 1) a ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS jobs, count(*) FILTER (WHERE x.status = 'finalized') AS finalized,
           count(*) FILTER (WHERE x.status = 'slashed') AS slashed,
           count(*) FILTER (WHERE x.status = 'reclaimed') AS reclaimed,
           COALESCE(sum(x.provider_amount::numeric), 0) AS earned,
           COALESCE(sum(x.slashed_amount::numeric), 0) AS slashed_amount
    FROM idx_jobs x WHERE x.chain_id = p.chain_id AND x.marketplace = p.address
      AND x.provider = p.args->>'provider') j ON true
WHERE p.contract = 'ComputeMarketplace' AND p.name = 'ProviderRegistered';
"""

ACCOUNTS = """
CREATE VIEW idx_accounts AS
SELECT c.chain_id, c.seq, c.args->>'account' AS account, c.address AS factory,
       COALESCE((p.args->>'paused')::boolean, false) AS paused, p.block_time AS paused_changed_at,
       c.tx_hash AS created_tx, c.block_number AS created_block, c.block_time AS created_at
FROM idx_events c
LEFT JOIN LATERAL (
    SELECT e.args, e.block_time FROM idx_events e
    WHERE e.chain_id = c.chain_id AND e.contract = 'AgentAccount' AND e.name = 'PausedSet'
      AND e.address = c.args->>'account' ORDER BY e.seq DESC LIMIT 1) p ON true
WHERE c.contract = 'AgentAccountFactory' AND c.name = 'AccountCreated';
"""

# One row per (validator, account, signer): its latest SessionEnabled. Uninstalling the validator ends every
# session of the account (SessionKeyValidator bumps the account's epoch); pausing only suspends them.
SESSIONS = """
CREATE VIEW idx_sessions AS
SELECT DISTINCT ON (s.chain_id, s.address, s.args->>'account', s.args->>'signer')
       s.chain_id, s.seq, s.address AS validator, s.args->>'account' AS account, s.args->>'signer' AS signer,
       s.args->>'sessionId' AS session_id, s.args->'config' AS config,
       (s.args->'config'->>'validAfter')::bigint AS valid_after,
       (s.args->'config'->>'validUntil')::bigint AS valid_until,
       EXISTS (SELECT 1 FROM idx_events r WHERE r.chain_id = s.chain_id AND r.address = s.address
               AND r.name = 'SessionRevoked' AND r.seq > s.seq
               AND r.parties @> ARRAY[s.args->>'account', s.args->>'signer']) AS revoked,
       EXISTS (SELECT 1 FROM idx_events u WHERE u.chain_id = s.chain_id AND u.address = s.args->>'account'
               AND u.name = 'ModuleUninstalled' AND u.seq > s.seq
               AND u.args->>'module' = s.address) AS uninstalled,
       s.tx_hash AS enabled_tx, s.block_time AS enabled_at
FROM idx_events s
WHERE s.contract = 'SessionKeyValidator' AND s.name = 'SessionEnabled'
ORDER BY s.chain_id, s.address, s.args->>'account', s.args->>'signer', s.seq DESC;
"""

# The hook forgets every cap when the account uninstalls it, without a CapSet.
CAPS = """
CREATE VIEW idx_caps AS
SELECT DISTINCT ON (c.chain_id, c.address, c.args->>'account', c.args->>'asset')
       c.chain_id, c.seq, c.address AS hook, c.args->>'account' AS account, c.args->>'asset' AS asset,
       CASE WHEN EXISTS (SELECT 1 FROM idx_events u WHERE u.chain_id = c.chain_id
                         AND u.address = c.args->>'account' AND u.name = 'ModuleUninstalled'
                         AND u.seq > c.seq AND u.args->>'module' = c.address)
            THEN '0' ELSE c.args->>'cap' END AS cap,
       c.block_time AS set_at
FROM idx_events c WHERE c.contract = 'SpendGuardHook' AND c.name = 'CapSet'
ORDER BY c.chain_id, c.address, c.args->>'account', c.args->>'asset', c.seq DESC;
"""


def upgrade() -> None:
    for script in (TABLES, JOBS, PROVIDERS, ACCOUNTS, SESSIONS, CAPS):
        for statement in script.split(";\n"):
            if statement.strip():
                op.execute(statement)


def downgrade() -> None:
    for view in ("idx_caps", "idx_sessions", "idx_accounts", "idx_providers", "idx_jobs"):
        op.execute(f"DROP VIEW {view}")
    for table in ("idx_rollbacks", "idx_events", "idx_blocks", "idx_state"):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP SEQUENCE idx_seq")
