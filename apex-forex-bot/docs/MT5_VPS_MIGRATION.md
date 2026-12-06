# ApexBridge VPS migration

1. Stop automation on the DEMO account. Drain the command queue and
   reconcile any delivered command without an outcome against the broker
   before moving the installation. Keep one terminal connected for each secret.
2. Install ApexBridge v2.16 and sync once on the source terminal. A terminal
   global variable is primary, with a matching binary mirror in MetaTrader's
   shared `Common/Files` directory. The default mirror is scoped to the
   terminal data directory. For a transfer where you can move files, set a
   unique `InstallStorageSlot` on the source, copy its corresponding
   `ApexBridgeInstallId_portable_<slot>.bin` to the destination's
   `Common/Files`, and configure the same slot on a destination without an
   existing ApexBridge ID. Use the slot for this migration only and stop the
   source before starting the copy.
3. Migrate the chart and EA inputs with a `SyncSeconds` value of 1–60.
   The destination can report `session_conflict` for up to 90 seconds after
   the source last synced. If it persists, verify the source and any extra EA
   attachments are stopped. If the destination reports
   `session_reconciliation_required`, keep automation stopped. Reconcile
   outstanding deliveries using the original session or broker history.
   Expiry alone cannot resolve a delivered order. Check the Journal and
   dashboard for a fresh accepted sync from the linked DEMO login and server
   before resuming.
4. Hosted MQL5 VPS migration may omit both terminal globals and local
   `Common/Files` files. If the destination reports `install_mismatch`,
   keep automation stopped, regenerate the bridge secret after resolving
   the queue, and enter the new secret in the VPS EA inputs. Verify the
   destination reconnects before reactivating. The server will refuse a
   different installation until the secret is rotated.
