# Upgrading a licensed cTrader container

The current image requires both a valid, persistent `TOKEN_ENCRYPTION_KEY`
and a reachable shared Redis backend. `LICENSE_KEY` identifies the licence.
It cannot encrypt the credentials or coordinate broker operations.

## Before moving from a LICENSE_KEY-only image

1. Pin the running deployment to its current tested image digest. Record
   the digest and back up the existing data directory or Redis database
   before changing the image. Keep the backup private because older local
   records can contain plaintext credentials.
2. Provision Redis and configure `REDIS_URL`, or configure both
   `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN`. Set a Fernet key
   through the host's secret manager. Keep the same key across restarts
   and replicas. Reuse an existing valid key if credentials were already
   encrypted.
3. Validate a separate instance with a DEMO account and a separate store.
   For an existing shared store, migrate and verify credential encryption
   before restarting automation. For a local-only deployment, stop the old
   instance first, reconnect cTrader on the new instance, restore account
   settings and reconcile positions before starting automation. The current
   image does not import an old local plaintext store into Redis automatically.
4. Switch to an explicitly tested version or digest after validating startup,
   broker reconnect and the position snapshot. Keep the old image and backup
   available during the cutover. Avoid rolling back against a store with
   newer encrypted records unless the older image can read them.

Production startup deliberately refuses missing encryption or missing shared
storage. Deriving a key from the licence, dropping credentials, or using a
process-local order ledger does not provide a safe transparent upgrade.

The Docker publish workflow currently updates the customer-facing
`apex-forex:latest` tag on a qualifying push to `main`. Before merging an image
with these requirements, protect installations still following the old
contract. Publish the new image to a versioned opt-in tag and move `latest`
only after customers have migrated, or pin every such installation first.
