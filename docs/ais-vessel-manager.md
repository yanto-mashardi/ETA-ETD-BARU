# Dynamic AIS vessel manager

Baseline: 42a091aebae553636ca1416f522c15b0d511d64a. The production comparison supplied on 17 December 2026 showed all inspected backend files and the legacy AIS poller matched the VPS checkout. Both AIS and ETA–ETD services, archive timer, YOLO and ON AIR were active. Old unparameterized API returned zero rows.

Use Inspection → Manager, existing administrator token. Add a 9-digit MMSI and select ships, then save. No URL is shown. Registry /var/lib/bima2-ais/vessels.json is durable, atomic and revision checked. AIS poller requests selected vessels only; the engine uses the same registry. Nonactive ships remain in historical trajectories and journals; reactivation requires a new post-activation fix. Open interrupted trips are marked INCOMPLETE_MONITORING_PAUSED without inventing a departure. New ships receive AIS but predictions remain gated pending model validation; unknown capacity is not guessed. Existing model release remains intact.

The existing 50862783 → 525100240 provider alias is preserved for normalization. Query requests canonical nine-digit MMSIs by default; only set BIMA2_AIS_QUERY_PROVIDER_ALIASES=1 in the AIS service if the provider confirms it accepts the eight-digit alias as a query value. This avoids invalidating an entire request on a provider that validates nine-digit MMSIs. Verify 525100240 separately in production.

## Deployment (only after CI success on exact main SHA)

```bash
cd /root/ETA-ETD-BARU
git switch main
git pull --ff-only origin main
bash scripts/deploy_ais_registry.sh --check <CI_GREEN_MAIN_SHA>
bash scripts/deploy_ais_registry.sh <CI_GREEN_MAIN_SHA>
```

The installer checks baseline drift, provider data with the current service environment, service state, and access restrictions. It installs only selected application/collector files and restarts the two affected services once. Backup is under /opt/BIMA2_NEXT/backup_ais_registry.*; automatic code rollback on smoke test failure. No archive, stock ledger, model, CCTV, YOLO or ON AIR service is deployed or restarted. Registry/data generated during deployment is preserved if rollback is necessary.

CI uses mock AIS provider and isolated temporary storage. It cannot validate live provider availability, production ACLs, or model performance on unseen vessels; these are explicit deployment/validation gates.
