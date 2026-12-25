# Runbook

Procedures for operating and recovering [Lagom's platform](platform.md). Run
commands from the repository root unless stated otherwise. The operator runs
cluster writes, shell access to the node and credential operations. Check
the [agent rules](../AGENTS.md) and set the correct Kubernetes context before
working against a live environment.

**Placeholders.** Keep identifying values out of the public repository.
Replace `<admin-user>`, `<operator-ssh-public-key>`, `<operator-tailscale-login>`,
`<tailnet>`, `<node-tailnet-ip>`, `<operator-email>` and `<team-name>` locally.
Tailscale lists the tailnet addresses. The Hetzner Console lists the public
addresses (`<ip>`, `<public-ip>`, `<public-ipv4>`, `<public-ipv6>`).
`<node-name>` is the target node and `<old-node-name>` the one it replaces.
Credentials come from the operator's password manager and stay out of chat,
shell history and unencrypted files.

## Provision the node

In Hetzner Console → Add Server, select a Debian 13 ARM CAX21 in `fsn1`,
IPv4 and IPv6 enabled, with local disk and no private network or server
backup. Attach a firewall allowing only Secure Shell (SSH, TCP port 22)
from your public address until [Tailscale access](#tailscale-acl-and-zero-inbound-ports)
works. Enable delete and rebuild protection.

Select your SSH key to avoid generating a root password. Paste the
configuration below as **Cloud config**, including its first line. cloud-init
reads it at first boot to create the operator's passwordless account and
disable root and password login. Verify that the selected key grants
administrative access before closing your bootstrap connection.

```yaml
#cloud-config
users:
  - name: <admin-user>
    groups: [sudo]
    shell: /bin/bash
    lock_passwd: true
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    ssh_authorized_keys:
      - <operator-ssh-public-key>
disable_root: true
ssh_pwauth: false
write_files:
  - path: /etc/ssh/sshd_config.d/10-hardening.conf
    content: |
      PermitRootLogin no
      PasswordAuthentication no
      KbdInteractiveAuthentication no
      AllowUsers <admin-user>
runcmd:
  - systemctl restart ssh
```

**Verify** — the host key changes on every creation, so remove the old entry
and compare the new fingerprint before trusting it:

```bash
ssh-keygen -R <ip>
ssh <admin-user>@<ip> 'sudo -n true && cloud-init status --long'
ssh <admin-user>@<ip> 'sudo sshd -T' | grep -E '^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication|allowusers) '
ssh root@<ip> true
```

Expected: `status: done` with `errors: []`; `permitrootlogin no`,
`passwordauthentication no`, `kbdinteractiveauthentication no`,
`allowusers <admin-user>`; and root refused with `Permission denied (publickey)`.

## Join the tailnet

Tailscale is the private network used to reach the node. On the node, install
it from Tailscale's official Debian repository:

```bash
curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg \
  | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.tailscale-keyring.list \
  | sudo tee /etc/apt/sources.list.d/tailscale.list
sudo apt-get update && sudo apt-get install -y tailscale
sudo tailscale up --hostname=<node-name>
```

Open the login URL, sign in and approve the machine without an auth key.
In *Machines →* `<node-name>`, disable key expiry so access survives the
normal re-authentication interval. On the operator's machine, install the
client with `brew install --cask tailscale-app` and join the same tailnet.

**Verify:**

```bash
tailscale status                   # both machines listed
tailscale ping <node-name>     # "via <public-ip>:41641" is direct; "via DERP(...)" is relayed
ssh <admin-user>@<node-name> hostname
tailscale status --json | jq '.Peer[] | select(.HostName=="<node-name>") | {Tags, KeyExpiry}'
```

The last command must print `"tag:lagom-node"` (after the ACL step below) and
`"KeyExpiry": null`, which is what *Disable key expiry* sets.

## Install k3s

k3s runs Kubernetes on the node. Give its server certificate the Tailscale
name and IP address, enable encryption at rest for Secret objects, and let
Argo CD install the storage class and metrics server. Write the configuration
and Go runtime memory cap before running the pinned installer. On the node:

```bash
IP=$(tailscale ip -4)
sudo install -d -m 0755 /etc/rancher/k3s
sudo tee /etc/rancher/k3s/config.yaml >/dev/null <<EOF
node-name: <node-name>
tls-san:
  - <node-name>.<tailnet>.ts.net
  - $IP
secrets-encryption: true
disable:
  - traefik
  - servicelb
  - local-storage
  - metrics-server
EOF
sudo chmod 0600 /etc/rancher/k3s/config.yaml
sudo install -d -m 0755 /etc/systemd/system/k3s.service.d
printf '%s\n' '[Service]' 'Environment=GOMEMLIMIT=900MiB' \
  | sudo tee /etc/systemd/system/k3s.service.d/memory.conf
curl -sfL https://get.k3s.io -o /tmp/k3s-install.sh
sudo INSTALL_K3S_VERSION="v1.36.5+k3s1" sh /tmp/k3s-install.sh
```

**Check the limit still has headroom** (after configuring the kubeconfig) whenever the cluster gains a component.
If collections run several times per second and the node's CPU is near 100%
while pods use little, the runtime has hit the limit — raise it and record
the measurement ([ADR-0011](adr/0011-memory-viability-on-4gb.md) notes):

```bash
kubectl get --raw /metrics | grep -E '^go_(memstats_sys_bytes|gc_gomemlimit_bytes|goroutines|gc_duration_seconds_count) '
kubectl get --raw /api/v1/nodes/<node-name>/proxy/stats/summary   # CPU of "kubelet" (k3s) vs "pods"
```

**Verify:**

```bash
sudo k3s kubectl get nodes        # <node-name>   Ready
sudo k3s secrets-encrypt status   # Encryption Status: Enabled
sudo k3s kubectl get --raw /metrics | grep '^go_gc_gomemlimit_bytes'   # 9.437184e+08
# from a machine outside the tailnet path, against the public IP:
for p in 22 80 443 6443 10250; do nc -z -G 5 -w 5 <public-ip> $p && echo "$p OPEN" || echo "$p closed"; done
```

Expected: only `22 OPEN` while the firewall still admits SSH.

## Tailscale ACL and zero inbound ports

The tailnet's default policy lets every device reach every other. The policy
below, applied in the admin console (*Access controls*), replaces it:

```jsonc
{
  "groups": {
    "group:operators": ["<operator-tailscale-login>"],
  },
  "tagOwners": {
    "tag:lagom-node": ["group:operators"],
  },
  "grants": [
    // Operators reach the node: SSH (break-glass) and the Kubernetes API only.
    {"src": ["group:operators"], "dst": ["tag:lagom-node"], "ip": ["tcp:22", "tcp:6443"]},
    // Each person's own devices keep reaching each other.
    {"src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"]},
  ],
  "tests": [
    {"src": "<operator-tailscale-login>", "accept": ["tag:lagom-node:22", "tag:lagom-node:6443"], "deny": ["tag:lagom-node:10250"]},
    {"src": "tag:lagom-node", "deny": ["<operator-tailscale-login>:22"]},
  ],
}
```

Then *Machines →* `<node-name>` *→ Edit ACL tags →* `tag:lagom-node`.

After the private connection works, remove the inbound rule for port 22.
Keep the firewall attached with zero inbound rules on both address families.
It shields the Kubernetes API (6443) and node agent (10250).

If Tailscale fails, add a temporary rule for port 22 from your current public
address, fix access over SSH, then remove the rule and repeat the checks.
Use the Hetzner rescue system if the node cannot boot.

**Verify** — from outside the tailnet, then through it:

```bash
for p in 22 80 443 6443 10250; do nc -z -G 5 -w 5 <public-ipv4> $p && echo "$p OPEN" || echo "$p closed"; done
for p in 22 80 443 6443 10250; do nc -6 -z -G 5 -w 5 <public-ipv6> $p && echo "$p OPEN" || echo "$p closed"; done
nc -z -G 5 -w 5 1.1.1.1 443                  # control: proves the probe can see an open port
for p in 22 6443 10250; do nc -z -G 5 -w 5 <node-name> $p && echo "$p OPEN" || echo "$p closed"; done
```

Expected: every public port closed while the control succeeds; over the tailnet
22 and 6443 open, 10250 closed.

## Operator kubeconfig

Fetched from the node, with the server address and every `default` name
replaced by the node's, then merged into `~/.kube/config` so the contexts of
other clusters stay. kubectl merges the files listed in `KUBECONFIG`, and
`config view --flatten` writes the result as one file with the certificates
inline:

```bash
umask 077 && mkdir -p ~/.kube && touch ~/.kube/config
ssh <admin-user>@<node-name> 'sudo cat /etc/rancher/k3s/k3s.yaml' \
  | sed -e 's#https://127.0.0.1:6443#https://<node-name>.<tailnet>.ts.net:6443#' \
        -e 's#: default$#: <node-name>#' > ~/.kube/<node-name>.yaml
KUBECONFIG=~/.kube/config:~/.kube/<node-name>.yaml kubectl config view --flatten > ~/.kube/config.merged \
  && mv ~/.kube/config.merged ~/.kube/config && rm ~/.kube/<node-name>.yaml
kubectl config get-contexts
kubectl --context <node-name> get nodes
```

The merge keeps the current context, so on a machine that already knew
another cluster, `kubectl` without `--context` still talks to that one. While
two clusters are in the file, **name the context on every command**:
`--context <node-name>` for `kubectl` and `kubeseal`, `--kube-context
<node-name>` for `helm`. The commands elsewhere in this runbook that carry no
context assume the current one is the right cluster: add the flag to them, or
switch first with `kubectl config use-context <node-name>`.

This file is the **cluster-admin credential** — a client certificate with every
right in the cluster. It never goes to Git or chat, `umask 077` keeps it
readable only by its owner, and it is not shared: per-developer RBAC replaces it
for anyone else (M7).

## Install Argo CD

Argo CD is installed once by hand, from the operator's machine over the
tailnet; after the handover below it manages itself
([ADR-0009](adr/0009-argocd-bootstrap-and-self-management.md)).

```bash
helm repo add argo https://argoproj.github.io/argo-helm && helm repo update argo
helm template argocd argo/argo-cd --version 10.10.3 -n argocd \
  -f infra/argocd/values.yaml > /tmp/argocd.yaml   # inspect before installing
helm install argocd argo/argo-cd --kube-context <node-name> --version 10.10.3 -n argocd --create-namespace \
  -f infra/argocd/values.yaml --wait
kubectl -n argocd get pods
```

Expected: `argocd-application-controller-0`, `argocd-repo-server` and
`argocd-redis` Running; `argocd-redis-secret-init` Completed. No Dex,
notifications, ApplicationSet or server Pods: the server's Deployment exists
at zero replicas, since the operator uses no UI and the CLI works with
`--core` ([ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)).

**Break-glass.** If a change to the values file breaks Argo CD, it cannot apply
its own fix. Revert the commit, then re-apply the chart by hand with the
`helm upgrade` form of the install command above (`helm upgrade argocd ...`
with the same flags); Argo CD resumes from `main`. Verify the same Pod and Application status.

## Hand over to Argo CD

Once `infra/` is on `main`, apply the root Application — the last
command run by hand against the cluster:

```bash
kubectl --context <node-name> apply -f infra/apps/root.yaml
kubectl -n argocd get applications
```

Expected within a few minutes: every Application in `infra/apps/`
`Synced` and `Healthy`. `root` syncing is also the proof that Argo CD can read
the repository.

On a fresh cluster, the database and sealed Secret Applications may try to
apply objects before their controllers install the new object types. Wait
for those controllers. If a sync remains failed after retries, the operator
can run `argocd app sync <app> --core --kube-context <node-name>` then check
for `Synced` and `Healthy`.

On first sync, Argo CD adopts the Helm bootstrap objects. If its own
Application stays out of sync after the controller restarts, run
`argocd app diff argocd --core --kube-context <node-name>` with the config's
namespace set to `argocd`. An empty diff means there is no change to apply.

## Deploy

Merge the reviewed pull request. The [reconciliation loop](platform.md#gitops--argo-cd)
applies the changes from `main`. Verify the revision and affected workload:

```bash
kubectl -n argocd get applications
kubectl -n argocd get application root -o jsonpath='{.status.sync.revision}'
```

The revision must match the merge or a later commit. Check the affected
Application is `Synced` and `Healthy` and run its procedure below.

**An image reaches prod by its merge**
([ADR-0060](adr/0060-one-environment-merge-to-prod.md)). A push to `main` that
changes the image's inputs runs the `images` workflow: `publish` builds and
pushes the image, then `deploy` pins `<commit-sha>@sha256:<digest>` in
`infra/dagster-prod/values.yaml` and pushes that commit,
`chore(prod): deploy the image built from <sha7>`. Its job summary says what it
did: `pinned …`, `prod already pins …`, or `… does not descend from: not pinned`
(an older build that finished after a newer one, left alone on purpose). After
Argo CD syncs, reload the code location before launching a run by hand, then
confirm the code server runs the new digest and the next scheduled runs succeed
([Dagster](#dagster)). If `deploy` fails, prod keeps the previous image: read
the job's log, and pin by hand meanwhile (below).

**Pin by hand, or roll back.** In a pull request, set
`dagster-user-deployments.deployments[].image.tag` in
`infra/dagster-prod/values.yaml` to the `<commit-sha>@sha256:<digest>` the
`publish` job's summary printed for the intended commit; it is guarded, so it
waits for the operator's approval. A rollback is such a pull request with the
previous digest; the next image built from `main` moves prod forward again. A
run that wrote wrong data is repaired by running the job again on the restored
image: the loads merge or replace, so nothing duplicates. If the lake itself
must go back, DuckLake keeps 7 days of snapshots
([lake maintenance](#the-open-meteo-jobs), *Retention*), and prod's Postgres,
which holds the catalog, is [backed up](#backup-and-restore).

**If the deploy key leaks**, delete it in the repository's *Settings → Deploy
keys*: the `deploy` job then fails on its push, and images are pinned by hand
until a new key is set up (*Retire staging*, step a).

**Remove an Application or a non-pruned object.** Before merging, identify
objects that [Argo CD leaves behind](platform.md#gitops--argo-cd) and plan
their retirement. Prefer a declarative cleanup where one is available.
After sync, confirm the object disappeared or that Argo CD no longer manages
it before the operator deletes any remaining approved object. Verify
`NotFound` for the intended object and health for its former dependencies.
Never delete a namespace as a shortcut unless its entire contents and data
are approved for removal.

Seven Applications set `prune: false`: `argocd`, `barman-cloud`,
`cert-manager`, `cloudnative-pg`, `local-path`, `postgres-prod` and
`sealed-secrets` (`grep -l 'prune: false' infra/apps/*.yaml`). In their
directories, deleting a file from Git leaves its object running: Argo CD marks
it as needing a prune and does nothing more, so the Application stays
`OutOfSync` and Grafana's `ArgoCDAppNotSyncedHealthy` fires until the object
is deleted. For `postgres-prod` that is the point: a removed file must never
take a database with it. After such a merge and its sync, list what is left
behind:

```bash
kubectl --context <node-name> -n argocd get applications -o json | python3 -c '
import sys, json
for a in json.load(sys.stdin)["items"]:
    for r in a["status"].get("resources", []):
        if r.get("requiresPruning"):
            print(a["metadata"]["name"], r["kind"], r.get("namespace"), r["name"])'
```

Each line is an object Git no longer holds. The operator deletes the ones
the pull request named, with `kubectl delete`, after the checks above; agents
do not delete cluster objects. Three lines are expected and stay:
`argocd`'s ServiceAccount, Role and RoleBinding `argocd-redis-secret-init`,
Helm hooks the chart recreates before each upgrade; a hook leaves the
Application `Synced`.

### Retire staging (once)

The staging environment was retired by
[ADR-0060](adr/0060-one-environment-merge-to-prod.md). Its manifests left Git in
the same pull request; what Git does not hold is removed by the operator, in
this order. Each step names its check.

**a. Before merge: the ruleset, the deploy key and the `deploy` environment.**
The pull request removes the CI job `promotion (prod pins only staging's
digests)`, so a required check of that name would wait forever, and adds the
`deploy` job, which needs a key to push the pin. Agents never change rulesets
or environments; the operator runs this from the repository root, with `gh`
logged in as an administrator. The private key never leaves the pipe into the
secret, and is deleted at the end:

```bash
# 1. A deploy key with write access; the private half becomes the environment's secret.
ssh-keygen -q -t ed25519 -N "" -C "lagom deploy (images.yml)" -f ~/lagom-deploy
gh repo deploy-key add ~/lagom-deploy.pub --repo FilipeFantini/lagom \
  --title "lagom deploy (images.yml)" --allow-write
# 2. The environment `deploy`, usable only by jobs on main, holding the key.
gh api -X PUT repos/FilipeFantini/lagom/environments/deploy --input - <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST repos/FilipeFantini/lagom/environments/deploy/deployment-branch-policies \
  -f name=main -f type=branch
gh secret set DEPLOY_KEY --repo FilipeFantini/lagom --env deploy < ~/lagom-deploy
rm ~/lagom-deploy ~/lagom-deploy.pub
# 3. The ruleset of main: drop the retired check, let deploy keys bypass.
id=$(gh api repos/FilipeFantini/lagom/rulesets -q '.[] | select(.name=="main") | .id')
gh api repos/FilipeFantini/lagom/rulesets/$id | python3 -c '
import json, sys
r = json.load(sys.stdin)
for rule in r["rules"]:
    if rule["type"] == "required_status_checks":
        p = rule["parameters"]
        p["required_status_checks"] = [c for c in p["required_status_checks"]
            if c["context"] != "promotion (prod pins only staging\x27s digests)"]
actors = [a for a in r.get("bypass_actors", []) if a["actor_type"] != "DeployKey"]
actors.append({"actor_id": None, "actor_type": "DeployKey", "bypass_mode": "always"})
print(json.dumps({"name": r["name"], "target": r["target"], "enforcement": r["enforcement"],
                  "conditions": r["conditions"], "rules": r["rules"], "bypass_actors": actors}))
' | gh api -X PUT repos/FilipeFantini/lagom/rulesets/$id --input - >/dev/null
```

Check each:

```bash
gh repo deploy-key list --repo FilipeFantini/lagom              # one key, read-write
gh api repos/FilipeFantini/lagom/environments/deploy/deployment-branch-policies -q '.branch_policies[].name'   # main
gh secret list --repo FilipeFantini/lagom --env deploy          # DEPLOY_KEY
gh api repos/FilipeFantini/lagom/rulesets/$id -q '.bypass_actors'   # [{"actor_id":null,"actor_type":"DeployKey","bypass_mode":"always"}]
gh api repos/FilipeFantini/lagom/rules/branches/main | grep -c "promotion (prod pins only staging's digests)"   # 0
```

After the merge, the `images` workflow of the merge commit runs `deploy`; its
summary must say `pinned …`, and `main` must hold the
`chore(prod): deploy the image built from …` commit. The `DeployKey` bypass is
documented by GitHub's REST API; if the push is refused anyway, the job fails
loudly, prod keeps its image, and the image is pinned by hand (*Deploy*).

**b. After merge: delete the namespace.** The root Application prunes the
Applications `dagster-staging` and `postgres-staging`. They carry no
finalizer, so what they created keeps running until the namespace goes.
Wait for both to be gone, then delete the namespace:

```bash
kubectl --context <node-name> -n argocd get applications | grep -c staging   # 0
kubectl --context <node-name> -n staging delete database.postgresql.cnpg.io --all
kubectl --context <node-name> delete namespace staging
kubectl --context <node-name> get namespace staging                        # NotFound
```

The two CloudNativePG `Database` objects (`dagster`, `lagom-dev`) carry the
finalizer `cnpg.io/deleteDatabase` with `databaseReclaimPolicy: retain`; the
operator only removes the finalizer, and deleting them before the `Cluster`
keeps the namespace from waiting on it. If the namespace stays
`Terminating`, `kubectl -n staging get database.postgresql.cnpg.io` names
what still holds a finalizer.

The only cluster-scoped object staging owns is the local-path
PersistentVolume of its Postgres (5 Gi, reclaim policy `Delete`), bound to
`staging/postgres-1`. It goes with its claim; check that only prod's volume
is left. A read-only inspection on 2026-12-13 found no ClusterRole,
ClusterRoleBinding, webhook or cluster-scoped CloudNativePG object tied to
staging.

```bash
kubectl --context <node-name> get pv   # one volume, claimed by prod/postgres-1
```

**c. Delete staging's R2 buckets.** `lagom-staging-lake`,
`lagom-staging-dashboards` and, if it is still there, `lagom-staging-backups`
(its writer went with [ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)).
R2 deletes only an empty bucket. In Cloudflare, *R2 → the bucket → Settings →
Object lifecycle rules*, add a rule that deletes objects 1 day after upload,
on the whole bucket. Once the bucket lists no object (the rule runs within a
day), delete the bucket. Before deleting `lagom-staging-dashboards`, remove
its custom domain `lagom-staging.ofantini.com` under *Settings → Custom
Domains*, which also removes its DNS record. The host's redirect rule
matches `lagom.ofantini.com` only
([publishing path](#the-dashboards-publishing-path)). Check that *R2* lists
no `lagom-staging-*` bucket and that
`curl -sS -o /dev/null -w '%{http_code}\n' https://lagom-staging.ofantini.com/`
prints `000` with `Could not resolve host`.

**d. Revoke staging's tokens.** In Cloudflare, *R2 → Manage API tokens*,
revoke the tokens scoped to the staging buckets: the lake writer
(`r2-lake`), the lake reader (`r2-lake-reader`) and the dashboards writer
(`r2-dashboards`), and the backup writer if it still exists. In GitHub,
revoke the classic `read:packages` token sealed as staging's `ghcr-pull`
([pull credentials](#pull-credentials), one token per namespace). Check
that only prod's tokens remain in each list.

**e. Delete the staging alarm.** In Healthchecks.io, delete the staging
project, or, where staging's check sits in the same project as prod's, the
check `lagom-usgs-staging` ([pipeline heartbeat](#pipeline-heartbeat)).
Check that prod's `lagom-usgs-prod` is still *up*.

## Sealed Secrets

Installed by Argo CD from `infra/apps/sealed-secrets.yaml`
([ADR-0010](adr/0010-sealed-secrets.md)). The operator needs `kubeseal`
(`brew install kubeseal`).

**Seal a secret.** The value is read without echo, so it stays out of the
terminal and the shell history; the file name ends in `-sealed.yaml`, the only
secret-like name `.gitignore` lets through:

```bash
read -rs VALUE
kubectl --context <node-name> create secret generic <name> -n <namespace> --from-literal=<key>="$VALUE" \
  --dry-run=client -o yaml | kubeseal --context <node-name> --format yaml > infra/<component>/<name>-sealed.yaml
unset VALUE
```

Verify `kind: SealedSecret`, the name and the namespace in the sealed file.
After merge, check `kubectl -n <namespace> get sealedsecrets` for
`SYNCED True` on that object.

The sealed file is bound to `<name>` and `<namespace>`: renaming it or applying
it elsewhere makes it undecryptable, by design.

**Back up the sealing key — the operator, once after install and after every
rotation.** Without this file a rebuilt cluster cannot decrypt anything in Git:

```bash
kubectl -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml > sealed-secrets-key.yaml
# add the file to 1Password as a Document, then delete the local copy
rm sealed-secrets-key.yaml
```

**Restore on a rebuild** — after Argo CD is installed and before the root
Application, so the controller finds the key when Argo CD first starts it and
never generates one of its own. Save the Document from 1Password to the home
folder (not a folder iCloud syncs), apply it, delete it:

```bash
kubectl --context <node-name> apply --dry-run=server -f ~/sealed-secrets-key.yaml   # "created (server dry run)"
kubectl --context <node-name> apply -f ~/sealed-secrets-key.yaml
rm ~/sealed-secrets-key.yaml
kubectl --context <node-name> -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key   # exactly one
```

If the API rejects the exported cluster's metadata, remove the object's
`resourceVersion`, `uid` and `creationTimestamp` before retrying. If the
controller is already running after key import, the operator restarts it
by deleting its Pod and waits for the replacement to become ready.

After Argo CD syncs, verify all SealedSecrets report `SYNCED True`. If
the old cluster is available, compare certificate fingerprints:

```bash
kubectl --context <node-name> get sealedsecrets -A
for c in <old-node-name> <node-name>; do kubeseal --context $c --fetch-cert | openssl x509 -noout -fingerprint -sha256; done
```

## Postgres

Prod runs as the CloudNativePG `Cluster` `postgres` in namespace `prod`
([ADR-0012](adr/0012-cloudnative-pg.md)), created by Argo CD from
`infra/postgres-prod/`. Services: `postgres-rw` (the primary, for
writes), `postgres-ro` and `postgres-r` (reads), all ClusterIP.

**Check it is healthy:**

```bash
kubectl -n argocd get application postgres-prod      # Synced / Healthy
kubectl -n prod get cluster postgres                 # "Cluster in healthy state"
```

**Run SQL as administrator.** There is no superuser password
(`enableSuperuserAccess: false`); the local socket inside the Pod is the way in:

```bash
kubectl --context <node-name> -n prod exec -it <postgres-pod> -c postgres -- psql
```

Run `SELECT current_user;` and confirm `postgres` before issuing SQL.

List credentials by name only with `kubectl -n prod get secrets -o name`.
Expect the generated `secret/postgres-app`. The operator handles values.

Prod's NetworkPolicy (`infra/postgres-prod/networkpolicy.yaml`) admits only
`prod` and the CloudNativePG operator. The operator checks it with this probe
from another namespace. Expect `BLOCKED`; the same command with `-n prod`
must print `REACHED` as a control.

```bash
kubectl --context <node-name> -n default run nettest --rm -i --quiet --restart=Never \
  --image=nginxinc/nginx-unprivileged:1.30.5-alpine@sha256:56b8272e43a0525f67aed68d1e0794a712d10e3e45a563e118e9a77c817e6f86 -- \
  sh -c 'nc -z -w 4 postgres-rw.prod.svc.cluster.local 5432 && echo REACHED || echo BLOCKED'
```

### Pull credentials

Every Pod that pulls a private image needs the Secret `ghcr-pull` (a sealed
`dockerconfigjson`, [ADR-0015](adr/0015-images-on-ghcr.md)) in its namespace;
without it the Pod stays in `ImagePullBackOff`.

**Seal a pull credential** — a classic token with only `read:packages`, one per
namespace. Paste the token at the prompt. Check the history search prints zero matches.

```bash
read -rs TOKEN && kubectl --context <node-name> create secret docker-registry ghcr-pull -n <namespace> \
  --docker-server=ghcr.io --docker-username=FilipeFantini --docker-password="$TOKEN" --dry-run=client -o yaml \
  | kubeseal --context <node-name> --format yaml > infra/postgres-<namespace>/ghcr-pull-sealed.yaml; unset TOKEN
grep -a -c 'ghp_' ~/.zsh_history ~/.zsh_sessions/* 2>/dev/null   # all 0: the token is in no history
```

After merge, verify the sealed Secret syncs and a Pod using the image
becomes ready without `ImagePullBackOff`. Revoke a token immediately if
it enters history or is exposed elsewhere, then seal a replacement.

### Pipeline heartbeat

Two alarms, kept apart
([ADR-0062](adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)):

- **The platform going silent:** Healthchecks.io, outside the node, expects a
  ping every 5 minutes from Grafana's *Watchdog* rule
  (`infra/grafana/provisioning/alerting.yaml`) and e-mails when it stops. It
  stops when the node, the cluster, Grafana or VictoriaMetrics does.
- **A pipeline run:** Dagster messages the Telegram chat at once when a run
  fails (`run_failure_alarm`), and once a day after 21:00 UTC with each job's
  runs of the last 24 hours (`daily_run_summary`).

**The check (the operator, once).** In the Healthchecks.io console, open the
existing check (`lagom-usgs-prod`; renaming it `lagom-platform` is optional,
its URL does not change). *Change Schedule…* → *Simple*: period **5 minutes**,
grace **10 minutes**. Keep e-mail as its integration. Grafana reads the check's
URL from the Secret `grafana-healthchecks` in `observability`
(`infra/observability/grafana-healthchecks-sealed.yaml`); to seal a new URL,
paste it when the command waits:

```bash
read -rs HC_URL && kubectl --context <node-name> create secret generic grafana-healthchecks -n observability \
  --from-literal=url="$HC_URL" --dry-run=client -o yaml \
  | kubeseal --context <node-name> --format yaml > infra/observability/grafana-healthchecks-sealed.yaml; unset HC_URL
```

**The bot in prod.** Dagster uses the bot Grafana uses, sealed for `prod` as
`dagster-telegram` (keys `bot-token`, `chat-id`,
`infra/postgres-prod/dagster-telegram-sealed.yaml`). A new token from BotFather
is sealed in both namespaces, `grafana-telegram` in `observability` and this
one, in the same change.

**Verify** after the change reaches the cluster:

1. *Alerting → Alert rules* in Grafana shows *Watchdog* firing, and the check
   in Healthchecks.io turns *up* within 5 minutes, with pings arriving every
   5 or 6 minutes.
2. The code server Pod is ready: it does not start without the bot's
   variables. *Automation → Sensors* shows `run_failure_alarm` and
   `daily_run_summary` running.
3. After 21:00 UTC, the chat receives the summary, and the sensor's cursor
   holds the date.
4. To prove the failure message, use an approved failure drill. Launch one
   failing run: on the `usgs` job page, *Materialize all* ▾ → *Open launchpad*
   → *Edit tags*, and give the tag `dagster-k8s/config` this value, which
   keeps the run's resources and points the catalog at a host that does not
   exist, so dlt fails before writing anything:

   ```json
   {"container_config": {"resources": {"requests": {"cpu": "50m", "memory": "768Mi"}, "limits": {"memory": "1536Mi"}}, "env": [{"name": "DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG", "value": "postgresql://alarm-test.invalid/none"}]}}
   ```

   The chat receives *Lagom: a run failed* with the job, the run ID and the
   error.

**When the e-mail arrives** from Healthchecks.io, the platform is silent:
check the node (`kubectl get nodes`), then Grafana's Pod and VictoriaMetrics'
in `observability`. **When a failure message arrives**, open the run in Dagster
by its ID. A message that could not be sent after three attempts leaves only a
failed tick in *Automation → Sensors*.

### The catalog's read-only role

The operator seals the catalog reader's password
([reader permissions](data.md#reader-permissions)). The plot renderer reads
it from the Secret. Run with shell pipeline failure propagation enabled
(`set -o pipefail`):

```bash
ns=prod
f="infra/postgres-$ns/lake-reader-credentials-sealed.yaml"
openssl rand -hex 24 | { read -r PW && kubectl --context <node-name> create secret generic lake-reader-credentials -n "$ns" \
  --type=kubernetes.io/basic-auth --from-literal=username=lake_reader --from-literal=password="$PW" \
  --dry-run=client -o yaml | kubeseal --context <node-name> --format yaml > "$f.tmp" && mv "$f.tmp" "$f" || rm -f "$f.tmp"; unset PW; }
```

Verify the output is a nonempty SealedSecret before committing it.
After merge, read the role's reconciliation status without reading
its password. Let the [maintenance job](data.md#orchestration--dagster-jobs)
refresh the grants. The operator can then verify them on the local socket:

```bash
kubectl -n <namespace> get cluster postgres -o jsonpath='{.status.managedRolesStatus.byStatus}'
kubectl -n <namespace> exec <postgres-pod> -c postgres -- psql -d lagom -At -c   "select has_schema_privilege('lake_reader','ducklake','USAGE'),
          has_database_privilege('lake_reader','lagom','CONNECT'),
          (select count(*) from information_schema.tables t
           where t.table_schema='ducklake'
             and not has_table_privilege('lake_reader', format('%I.%I', t.table_schema, t.table_name), 'SELECT'))"
```

Expect `lake_reader` reconciled, `grant_lake_reader` successful and
`t|t|0` from SQL. If grant renewal fails, check the role status and the
SealedSecret's sync. To rotate the password, seal for that namespace only,
merge, and verify the next render. Restart readers that hold the old value.

### The dashboards' publishing path

Configure the dashboards bucket as public through its custom domain,
with `r2.dev` disabled and a minimum TLS version of 1.2. The public
hostname is `lagom.ofantini.com`. Create a token with read access only to
`lagom-prod-lake`, and a token with read/write access only to
`lagom-prod-dashboards`. Confirm each token's scope in Cloudflare.

Seal the tokens from the repository root with the correct cluster context
and `set -o pipefail`. Use the prompts for the access key ID, secret and
account endpoint. The function validates their shape before saving:

```bash
seal_r2() {  # seal_r2 <namespace> <secret name> <file name>
  local ns="$1" name="$2" f="infra/postgres-$1/$3" key secret endpoint
  # printf, not `read -p`: in zsh, macOS's shell, -p reads from a coprocess.
  printf '%s access key ID (%s): ' "$name" "$ns"; read -rs key; echo
  printf '%s secret access key (%s): ' "$name" "$ns"; read -rs secret; echo
  printf '%s endpoint (%s): ' "$name" "$ns"; read -rs endpoint; echo
  if [[ $key =~ ^[0-9a-f]{32}$ && $secret =~ ^[0-9a-f]{64}$ &&
        $endpoint =~ ^https://[0-9a-f]{32}\.r2\.cloudflarestorage\.com$ ]]; then
    kubectl --context <node-name> create secret generic "$name" -n "$ns" --from-literal=ACCESS_KEY_ID="$key" \
      --from-literal=ACCESS_SECRET_KEY="$secret" --from-literal=ENDPOINT="$endpoint" \
      --dry-run=client -o yaml | kubeseal --context <node-name> --format yaml > "$f.tmp" && mv "$f.tmp" "$f" && echo "ok: $f" \
      || { rm -f "$f.tmp"; echo "FAILED: $f"; }
  else
    echo "REJECTED $ns/$name: lengths ${#key} ${#secret} ${#endpoint}, expected 32 64 65"
  fi
  unset key secret endpoint
}
seal_r2 prod r2-lake-reader r2-lake-reader-sealed.yaml
seal_r2 prod r2-dashboards r2-dashboards-sealed.yaml
```

Check both outputs are nonempty SealedSecrets before committing them.
After merge, verify each SealedSecret is `SYNCED True`, and
[pin the image](#deploy). Check:

1. The `dashboards` run succeeds and logs `earthquakes.html`
   and `earthquakes_short.html` as published.
   Also check the job's configuration in the Launchpad. It names the reader
   and dashboards credentials and nothing from `postgres-app`.
2. `curl -fsSI https://lagom.ofantini.com/earthquakes.html` returns
   200 with HTML and `cache-control: public, max-age=300`.
   Open the page and confirm its UTC build timestamp is near the run time.
3. Read the run's logged memory peak, which includes subprocesses and short
   spikes that `kubectl top` can miss. Compare it with the
   [job limit](platform.md#resource-budget). Investigate within 100 MiB
   of the limit before changing resource requests. That peak counts the page
   cache: the `resident memory peak` line after it gives the processes' own
   peaks and how often the container reached its limit (`max`) or had a
   process killed (`oom_kill`). A peak at the limit with resident peaks well
   below it and no kill is reclaimed cache, not a shortage.
4. In an approved failure drill with a UI, launch `dashboards` with a copy of
   its job tag and set `PGPASSWORD` to `wrong-password-for-test`. Confirm
   validation fails, logs and the alert omit the test and real passwords,
   and the previously published page is still served.

The `dashboards` run also publishes dbt's documentation
([ADR-0056](adr/0056-the-data-console.md)), after the reports. In
the same run, check:

5. The log says `published docs/index.html` and holds two `memory peak of the run's container` lines,
   one after the reports and one after the documentation. The second is the run's
   peak so far; the documentation's own cost is read from the two, and compared
   with the job limit as in step 3.
6. `curl -fsSI https://lagom.ofantini.com/docs/index.html` returns 200
   with HTML and `cache-control: public, max-age=300`.
7. `curl -fsS https://lagom.ofantini.com/docs/index.html | grep -c
   '"send_anonymous_usage_stats": false'` prints `1`: the page does not load a
   tracker. The reports still answer 200 at the root (step 2).
8. The same page holds `<link rel="icon" type="image/svg+xml" href="data:` and
   not `favicons/favicon.ico`, and its overview starts with *Lagom* and links
   to `ofantini.com`. Open it and confirm the tab shows the site's icon.

R2's custom domain serves no index document: `/` answers 404. One redirect
rule in the `ofantini.com` zone sends the host's `/` to the portal
([ADR-0063](adr/0063-the-portal-every-project-and-tool-one-click-away.md)).
In the Cloudflare dashboard, under **Rules → Redirect Rules**, it is a single
redirect:

| Field | Value |
|---|---|
| Rule name | `lagom: entry to the portal` |
| When incoming requests match | *Hostname* equals `lagom.ofantini.com` **and** *URI Path* equals `/` |
| Type | Static |
| URL | `https://lagom.ofantini.com/portal/index.html` |
| Status code | 302 |
| Preserve query string | off |

The status is 302, temporary, so that no browser keeps the target if the
entry changes again. The rule matches only `/`: every report, the portal and
`docs/index.html` are served as before. It replaced the rule
`lagom: entry to the documentation`, which sent `/`, `/docs` and `/docs/` to
dbt's documentation before the portal existed
([ADR-0056](adr/0056-the-data-console.md)); every link to the documentation
is now `/docs/index.html`, from the portal. Check the host:

```bash
h=lagom.ofantini.com
curl -sS -o /dev/null -w "$h/ %{http_code} %{redirect_url}\n" "https://$h/"
for page in portal/index.html portal/endurance.html portal/seismic.html portal/platform.html docs/index.html earthquakes.html; do
  curl -fsS -o /dev/null -w "$h/$page %{http_code}\n" "https://$h/$page"
done
curl -fsS "https://$h/portal/index.html" | grep -c 'aria-label="Tools and documentation"'
```

`/` prints `302 https://lagom.ofantini.com/portal/index.html`, each page `200`,
and the last line `1`.

**A new project, tool or job.** The portal lists what the registries name:
`data/portal/projects.yaml` (a folder under `models/marts/` and a job tag per
project), `data/portal/jobs.yaml` (each job in plain words) and
`data/portal/tools.yaml` (each path routed for `ops.ofantini.com`). CI's `test_every_project_job_and_tool_has_its_link` fails
on anything they miss; add the entry in the same change.

A run that fails after the reports leaves them current and the documentation
as it was; the failure names the check that refused the page.

If a command times out, check its duration and which render stage failed
before changing the image. If telemetry stalls, ADR-0044 decision 9 describes
the setting to disable it. To rotate a token, seal its replacement and
verify a fresh run before revoking the old token.

## Operator UIs behind Cloudflare Access

Use this order so [Access](platform.md#access-channels) protects the hostname
before it serves a tool. Bookmark `https://ops.ofantini.com/dagster/` with
the trailing slash to avoid a plain HTTP redirect.

1. Enable two-factor authentication on the Cloudflare account and the
   mailbox that receives codes. Store recovery codes in the password manager.
2. In **Zero Trust**, use a neutral team name and the Free plan. Add
   **One-time PIN** under *Integrations → Identity providers*.
3. In *Access controls → Applications*, add a self-hosted application
   **Lagom operator tools** for `ops.ofantini.com`, with the path empty to
   cover the whole hostname. Allow only `<operator-email>`, with no
   *Everyone* or *Bypass* policy. Select One-time PIN alone, instant
   authentication, a 24-hour session and Binding Cookie.
4. Read the **Application Audience (AUD) Tag** from the application's
   additional settings and the team name from Zero Trust settings.
   Use them in `infra/cloudflared/config.yaml`. For the zone, enable
   **Full (strict)**, **Always Use HTTPS**, minimum TLS 1.2, DNSSEC
   (signed Domain Name System records), and registrar lock. Keep the
   hostname's record proxied to the tunnel, with no node address in DNS.

**5. The tunnel and its token**, on the operator's Mac, from the repository's
root. The token goes straight from `cloudflared` into `kubeseal` and is never
shown:

```bash
brew install cloudflared
cloudflared tunnel login                  # browser: authorise the zone ofantini.com; writes ~/.cloudflared/cert.pem
cloudflared tunnel create lagom           # writes ~/.cloudflared/<tunnel-id>.json
cloudflared tunnel route dns lagom ops.ofantini.com
cloudflared tunnel token lagom \
  | kubectl --context <node-name> create secret generic cloudflared-token -n cloudflared --from-file=token=/dev/stdin --dry-run=client -o yaml \
  | kubeseal --context <node-name> --format yaml > infra/cloudflared/token-sealed.yaml
grep -c 'token:' infra/cloudflared/token-sealed.yaml   # 1: one sealed key
rm ~/.cloudflared/cert.pem ~/.cloudflared/<tunnel-id>.json
```

Once `config.yaml` holds the team name and AUD tag, check that `cloudflared`
reads its rules as intended. The rules sit inside a ConfigMap, so the first
command extracts them:

```bash
sed -e '1,/config.yaml: |/d' -e 's/^    //' infra/cloudflared/config.yaml > /tmp/cloudflared.yaml
cloudflared tunnel --config /tmp/cloudflared.yaml ingress validate                                   # OK
cloudflared tunnel --config /tmp/cloudflared.yaml ingress rule https://ops.ofantini.com/dagster/runs   # prod's rule
cloudflared tunnel --config /tmp/cloudflared.yaml ingress rule https://ops.ofantini.com/               # the 404 rule
rm /tmp/cloudflared.yaml
```

**6. Merge** the pull request holding `token-sealed.yaml`, the filled-in
`config.yaml` and the Dagster path prefixes. Argo CD creates the namespace,
the Secret and the Pod, and updates the prod webserver.

**Verify:**

```bash
kubectl --context <node-name> -n cloudflared get pods                       # cloudflared 1/1 Running
kubectl --context <node-name> -n cloudflared logs deploy/cloudflared | grep -c 'Registered tunnel connection'   # 4
kubectl --context <node-name> -n prod get pods -l component=dagster-webserver      # 1/1 Running: the probe follows the prefix
curl -sS -o /dev/null -w '%{http_code}\n' https://ops.ofantini.com/dagster/server_info
# 302: unauthenticated login redirect
```

In a private window, verify Access asks for a code and an approved address
can open Dagster. An address outside the policy receives no code. Navigate to
Runs, Jobs and Assets under the same prefix. Confirm an active run updates
without reloading. The ingress tests check configuration, while the browser
check verifies the access path. A direct bypass of Access is untested.

**Add a tool**:

1. Configure the tool and its health probe to serve under the chosen prefix.
2. Add a rule in `config.yaml`, before the final 404:
   - `hostname: ops.ofantini.com`;
   - `path: ^/<tool>(/.*)?$`;
   - the tool's Service.

   Then bump `lagom.dev/config-revision` in `deployment.yaml`.
3. If the tool runs in `prod`, add a NetworkPolicy like
   `allow-cloudflared-to-dagster-webserver`.

Repeat the ingress and authenticated browser checks for the new path.

Troubleshoot by symptom: 1033 means the tunnel is disconnected; 404 means
the route did not match; 502 means the Service did not answer; a 403 after
login calls for checking `audTag`. If styles or links break, confirm the
tool's path prefix matches the tunnel rule. To reach prod over the tailnet
during a tunnel outage:

```bash
kubectl --context <node-name> -n prod port-forward svc/dagster-dagster-webserver 3000:80
```

Open `http://localhost:3000/dagster/` and close the forward when done.

## Observability

The metrics stack and Grafana's alerts to Telegram
([Platform](platform.md#observability),
[ADR-0061](adr/0061-alerts-from-grafana-to-telegram.md)). Open
`https://ops.ofantini.com/grafana/`, with the trailing slash, after the same
Access login as Dagster. Every user is a Viewer. *Overview* lists firing
alerts and the node's headline figures; *Node* has the history.

### The home page and the root address

Grafana opens on *Ops*, a dashboard of links to every operator tool
(`infra/grafana/provisioning/dashboards.yaml`, set as home by
`GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH` in `infra/grafana/values.yaml`).
A new tool gets its link there in the change that adds it.

`https://ops.ofantini.com/` alone answers 404 from the tunnel, which routes
only `/dagster` and `/grafana`. A Cloudflare redirect rule sends that exact
path to Grafana, so the bare address opens the list. The operator creates it
once, in the Cloudflare dashboard:

1. Select the zone `ofantini.com`, then *Rules → Overview → Create rule →
   Redirect Rule*.
2. Name it `ops root to Grafana`. Under *If incoming requests match…*,
   choose *Custom filter expression*: field *Hostname* equals
   `ops.ofantini.com`, **And** field *URI Path* equals `/`.
3. Under *Then…*: type *Static*, URL `https://ops.ofantini.com/grafana/`,
   status code `302`, *Preserve query string* off. Deploy.
4. Verify: `curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://ops.ofantini.com/`
   prints `302 https://ops.ofantini.com/grafana/` or Access's login
   redirect; after the login, the browser lands on *Ops*.

The rule only moves a visitor from one protected path to another: Access
covers the whole hostname, so it opens nothing. To undo it, delete the rule.

### First deploy

1. **The bot (the operator, once).** Create it with BotFather, add it to the
   chat that should receive alerts, and read the chat's ID. Seal both, without
   echo, as `grafana-telegram` in `observability`, keys `bot-token` and
   `chat-id` ([Sealed Secrets](#sealed-secrets)); the file is
   `infra/observability/grafana-telegram-sealed.yaml`. Keep the token in the
   password manager.
2. **Merge.** Argo CD creates the namespace and the five Applications
   (`observability`, `victoria-metrics`, `node-exporter`,
   `kube-state-metrics`, `grafana`) and restarts `cloudflared` with the
   `/grafana` rule. The Access application already covers the whole
   hostname; it needs no change.
3. **Verify the stack:**

   ```bash
   kubectl --context <node-name> -n argocd get applications            # the five above Synced and Healthy
   kubectl --context <node-name> -n observability get sealedsecrets    # grafana-telegram SYNCED True
   kubectl --context <node-name> -n observability get pods             # four Pods Running and Ready
   kubectl --context <node-name> -n observability logs deploy/grafana | grep -E 'finished to provision (alerting|dashboards)'
   curl -sS -o /dev/null -w '%{http_code}\n' https://ops.ofantini.com/grafana/api/health   # 302: Access asks for a login
   ```

   In a private window, open Grafana, log in with Access's code and check
   that *Overview* shows the node's figures, that *Alerting → Alert rules*
   lists the nine rules in folder *Lagom*, all *Normal* but *Watchdog*, which
   is always *Firing* (ADR-0062), and that the user menu
   shows the role Viewer. A 401 page means Grafana refused the token: check
   that `auth.jwt` in `infra/grafana/values.yaml` holds the same team name
   and audience tag as `infra/cloudflared/config.yaml`.
4. **Verify the targets.** No `ScrapeTargetDown` after 10 minutes means every
   target answers. To see them, over the tailnet:

   ```bash
   kubectl --context <node-name> -n observability port-forward svc/victoria-metrics 8428
   ```

   and open `http://localhost:8428/targets`: every job `up`. Close the forward.
5. **Verify Telegram.** Grafana's *Test* button on the contact point needs the
   Editor role, which no user has, so the drill makes a real alert. A Pod that
   exits at once restarts three times within about a minute, which fires
   `PodRestarting`:

   ```bash
   kubectl --context <node-name> -n default run alert-drill --restart=Always \
     --image=busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec \
     --overrides='{"spec":{"containers":[{"name":"alert-drill","image":"busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec","command":["false"],"resources":{"requests":{"cpu":"10m","memory":"8Mi"},"limits":{"memory":"16Mi"}}}]}}'
   ```

   Within about 3 minutes the chat receives `🔴 PodRestarting` in bold,
   naming `default/alert-drill/alert-drill`, then `warning · since …` and an
   *Open in Grafana* link to the *Node* panel. Then delete it; its series
   disappear with it, and `✅ PodRestarting · resolved` follows within about
   10 minutes:

   ```bash
   kubectl --context <node-name> -n default delete pod alert-drill
   ```

   No message: read `kubectl -n observability logs deploy/grafana | grep -i telegram`.
   `401 Unauthorized` is the token, `400 chat not found` the chat ID or a bot
   that is not in the chat.
6. **Healthchecks.io keeps e-mail.** Its check is the dead-man's switch: it
   reports the node, or Grafana, going silent, which nothing inside the
   cluster can. Leave its alarms on e-mail, with no Telegram integration, so
   that no signal reaches the operator twice
   ([ADR-0061](adr/0061-alerts-from-grafana-to-telegram.md), amendment).
7. **Measure (ADR-0059, decision 6).** After 24 hours, read
   `kubectl top pods -n observability` at several times, or the *Memory by
   namespace* panel, set each request from it in the component's values, and
   update [Platform](platform.md#resource-budget).

### The pipelines' metrics

*Overview* shows each stage's and each job's last run, and *Pipelines* their
history, the rows and the checks that did not pass
([the metrics](data.md#metrics-in-victoriametrics)). When they show nothing new
although runs finish, open *Automation → Sensors → `stage_metrics`* in Dagster:

- **a failed tick** names the reason. `HTTP 5xx` or `ConnectionError`:
  VictoriaMetrics is down or full. `ConnectTimeout`: a NetworkPolicy. The runs
  are sent when it answers again; nothing is to be done by hand;
- **a tick that says `sent N samples`** while the panel is empty: read
  `vm_rows_invalid_total` in Grafana's *Explore*, or over the port-forward above.

To send runs again, up to the 30 days VictoriaMetrics keeps, set the sensor's
cursor in the same page to a UTC time such as `2026-12-20T00:00:00+00:00`. A
sample sent twice counts once.

### When an alert arrives

A message names the rule, the severity, the object and the value, and links
to the panel. Firing alerts are repeated every 4 hours while they last; a
resolved message follows when the condition clears.

| Rule | First checks |
|---|---|
| `NodeMemoryLow` | *Memory by namespace* for what grew; `kubectl top pods -A --sort-by=memory`. A run in progress is the usual peak: let it finish, then compare with [the run's memory](data.md#memory-of-a-run). If a resident Pod grows without bound, restart it and open an issue |
| `RootDiskUsageHigh` | Postgres' WAL first: `kubectl -n prod get cluster postgres` for a failing archive ([Backup and restore](#backup-and-restore)); then images (`sudo k3s crictl rmi --prune` on the node, by the operator) and VictoriaMetrics' volume |
| `ContainerOOMKilled` | `kubectl -n <namespace> describe pod <pod>`: *Last State: OOMKilled*. A run's: its memory peak in the run's logs; a resident's: its working set on *Node*. Raise the limit or fix the cause, through a pull request and the [budget](platform.md#resource-budget) |
| `PodRestarting` | `kubectl -n <namespace> logs <pod> --previous` and `describe pod` for the exit reason |
| `WorkloadNotAvailable` | `kubectl -n <namespace> describe deploy/<name>` (or `sts`, `ds`) and its Pods' events: an image that does not pull, a Pod that does not get ready, no room to schedule |
| `ArgoCDAppNotSyncedHealthy` | `argocd app get <name> --core` for the resource that is out of sync or degraded; a sync error names it |
| `ScrapeTargetDown` | the target's Pod is running? Then a NetworkPolicy or a moved port: compare with `infra/observability/networkpolicy.yaml` and the scrape job |
| `PostgresProdDown` | `kubectl -n prod get cluster postgres` and `kubectl -n prod logs postgres-1 -c postgres`; nothing runs until it is back ([Postgres](#postgres)) |
| `DatasourceNoData` | a rule's metric disappeared: its exporter, or a renamed metric after an upgrade. `DatasourceError`: VictoriaMetrics did not answer |

### Silence or pause an alert

Viewers cannot create a silence, and a silence would not survive Grafana's
restart. A rule that alerts for a known reason, during planned work, is
paused in Git: set `isPaused: true` on it in
`infra/grafana/provisioning/alerting.yaml`, bump
`lagom.dev/config-revision` in `infra/grafana/values.yaml`, and merge; revert
both afterwards. Until the merge, the 4-hour repeat limits the noise.

### Change a rule, the contact point or a dashboard

Edit the files in `infra/grafana/provisioning/`. Grafana reads the alerting
files at start only and refuses to start when one is invalid, so a change to
`alerting.yaml` also bumps `lagom.dev/config-revision` in
`infra/grafana/values.yaml`. Dashboards are reread every 60 seconds. Keep each
dashboard's `uid` and each panel's `id`: the rules link to them.

### Revoke the bot

If the token leaks, revoke it in BotFather (`/revoke`), seal the new one
(*First deploy*, step 1) and merge. Until then Grafana's notifications fail,
and its log says so; the dead-man's switch is unaffected.

## Backup and restore

Only prod has a [database backup](platform.md#backups). For a new backup
destination, create `lagom-prod-backups` in Western Europe and grant a new
R2 token read and write on that bucket alone. Seal it with the
[R2 helper above](#the-dashboards-publishing-path):

```bash
seal_r2 prod r2-backups r2-backups-sealed.yaml
```

Check the output is a nonempty SealedSecret. Reuse prod's `ObjectStore`,
`ScheduledBackup` and `spec.plugins` declarations and merge. Verify the
SealedSecret syncs and the Postgres Pod runs with its backup sidecar.

**Check it works:**

```bash
kubectl --context <node-name> -n prod get cluster postgres -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
kubectl --context <node-name> -n prod get backups
kubectl --context <node-name> -n prod logs <postgres-pod> -c plugin-barman-cloud --since=10m | grep -E 'Archived WAL file|Backup completed'
```

`ContinuousArchiving=True` and `LastBackupSucceeded=True` are the pass. If
archiving fails, Postgres keeps the WAL it could not ship on its volume, so
the volume grows: read the sidecar's log.

If the immediate backup runs before its sidecar is ready, the operator
takes a one-shot backup after the Pod is ready:

```bash
N=manual-$(date -u +%Y%m%d%H%M)
kubectl --context <node-name> -n prod apply -f - <<YAML
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata: {name: $N}
spec:
  cluster: {name: postgres}
  method: plugin
  pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}
YAML
kubectl --context <node-name> -n prod wait backup/"$N" --for=jsonpath='{.status.phase}'=completed --timeout=600s
```

**Test a restore** into a temporary Cluster in prod with the operator's
go-ahead. It reads the bucket and does not archive back to it. Before
starting, confirm the node has enough memory and disk for a second database.
Use the prod image digest in the manifest. Then verify the restored catalog
and database against a known recovery point before removing the copy.

```bash
kubectl --context <node-name> -n prod apply -f - <<'YAML' && kubectl --context <node-name> -n prod wait cluster/restore-test --for=condition=Ready --timeout=900s
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: restore-test
spec:
  instances: 1
  imageName: <the imageName of prod's Cluster>
  storage: {size: 5Gi, storageClass: local-path}
  resources:
    requests: {cpu: 10m, memory: 128Mi}
    limits: {memory: 512Mi}
  bootstrap:
    recovery: {source: origin, database: lagom, owner: lagom}
  externalClusters:
    - name: origin
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters: {barmanObjectName: r2-backups, serverName: postgres}
YAML
kubectl --context <node-name> -n prod get cluster restore-test
kubectl --context <node-name> -n prod exec <restore-test-pod> -c postgres -- psql -d lagom -At -c "select count(*) from ducklake.ducklake_snapshot"
```

Expect a healthy Cluster and the catalog snapshots up to the last archived
write-ahead log (WAL) segment. Compare snapshot IDs and the stored data
against the selected recovery point. Recent changes on the live Cluster
may be newer than that point. The operator deletes the test Cluster with
`kubectl --context <node-name> -n prod delete cluster restore-test` after verification, then
checks that the Cluster and its volume claim are gone.

To check retention, compare expired backups with the bucket's
`postgres/base/` listing in Cloudflare. Verify the ObjectStore's
`status.serverRecoveryWindow.firstRecoverabilityPoint` advances and the
sidecar log shows deletion without `BadDigest` or `DeleteObjects` errors.

## Dagster

[Deployment](platform.md#dagsters-deployment) describes the resident Pods and
[data](data.md#orchestration--dagster-jobs) lists the jobs. Check the Application
and filter the Pods in the intended namespace:

```bash
kubectl -n argocd get application dagster-prod
kubectl -n prod get pods | grep dagster
```

Expect `Synced` and `Healthy`, a ready daemon, code server and webserver.
To find a run before its Pod is collected:

```bash
kubectl -n prod get jobs | grep dagster-run
kubectl -n prod logs job/dagster-run-<run-id> | grep -E ' - (RUN_SUCCESS|RUN_FAILURE|STEP_SUCCESS|STEP_FAILURE) - |loaded .* rows|PASS=|published '
kubectl -n prod logs deploy/dagster-daemon --since=1h | grep -E 'schedule|Launched'
```

Compare the code server and run Pod's `spec.containers[].image` digest
with the pull request. `usgs` must complete ingestion and dbt. The
dashboard run must publish its board.

Open [Dagster](https://ops.ofantini.com/dagster/), then *Runs*.
For a manual run, use the named job's page and its Launchpad. The
asset catalog can start an implicit job without the named job's resource
or credential tags. After a code image change, reload the code location
under *Deployment* before launching a run. Verify the job's tags and
that the run appears in *Runs*. If a run is already active the second
run queues.

For a Pod in `ContainerCreating`, inspect `kubectl describe pod`: a
first image pull must progress to ready. If the daemon or webserver
restarts repeatedly, check `kubectl logs --previous` and the readiness
of the `dagster` database and code server. If the pipeline runs but the
alarm is stale, inspect the daemon's sensor ticks as described in
[Pipeline heartbeat](#pipeline-heartbeat).

### The Open-Meteo jobs

Two jobs load the Open-Meteo weather and air quality and build their models
([data](data.md#orchestration--dagster-jobs),
[source](../data/sources/open_meteo/README.md)): `open_meteo_live` every two hours at :20
and `open_meteo_history` daily at 03:40 (UTC). They take their turn in the run slot, under
the pipeline tag `open_meteo`, which the run queue limits to one run, and use the same Pod
resources and credentials as `usgs`. A failure of either calls `run_failure_alarm`; **there
is no Healthchecks.io check of their own**, because that sensor covers every job's failure
and the freshness checks cover silence
([pipeline heartbeat](#pipeline-heartbeat)).

**The environment variable.** `infra/dagster-prod/values.yaml` sets
`LAGOM_ENVIRONMENT=prod` on the code server, and every run inherits it. It
decides the cities (203 in prod, the 5 of the `dev` subset in a local run) and how long
forecasts are kept (30 and 7 days). A
missing or unknown value fails the Open-Meteo asset and the maintenance step with
`environment variable LAGOM_ENVIRONMENT is not set` (or `is 'x'`), before they touch the lake;
the code location still loads and `usgs` still runs. **Roll it out in this order:** the
values first (a variable the image does not read is inert), then the image that reads it. An
image pinned before the values carry the variable makes the maintenance job
fail every night.

**First load in a new lake.** The jobs read each other's tables only through dbt, so
the first runs have an order. `open_meteo_live` builds a forecast that joins air quality, so
it fetches air quality at 10:20 and 22:20 **and on any run while the air-quality table has no
rows**: the first live run in an environment creates the table itself, and no run waits for
10:20 or 22:20. `open_meteo_history` builds the history models, which the live job's models
do not read. So after the image reaches a new lake either job may run first; check that
a history run ends `PASS=` with no error, then that a live run does. **Run the history job
before the next `usgs`**: until a history run has built its models, the
`dashboards` run after `usgs` fails in its `docs` step with `catalog.json has no columns for:
model.lagom.fct_conditions_hourly, …` (staging, 2026-11-29 18:01 UTC). The reports are already
published by then; only the documentation page stays stale. Launch
`open_meteo_history` from its job page right after the image is pinned, away from 06:00 and
18:00 UTC: it took 21 minutes in staging's first run.

**Rebuild `fct_conditions_hourly` whole (`--full-refresh`).** The table is incremental: a
normal run touches only the keys loaded since the last build. A change to its columns (the
contract fails the build loudly) or to its logic needs it rebuilt whole, and that is the one
operation that does not fit a run's 1.5 GiB: at prod size it took about 1.6 to 1.8 GiB of
anonymous memory (measured on synthetic data, so allow more). **Never in the normal run
Pod.** In prod, check the node has room first (`kubectl top node`): the larger limit is a
burst the budget does not count. Then, on the `open_meteo_history` job page, select the
asset `gold/fct_conditions_hourly` alone in the graph and open the Launchpad from
*Materialize selected* ▾. Selecting the model, not the whole job, matters: the job's load
step yields nothing when it makes no request, which is most days, and Dagster then skips the
dbt step, so the run would succeed without rebuilding anything. In *Edit tags*, add
`lagom/dbt-full-refresh` with the value `true`, and give `dagster-k8s/config` this value. A
run's tag replaces the job's tag of the same key whole, so it repeats the run's request and
credentials and the history job's one-hour stop, and changes only the memory limit and
DuckDB's, which is why it is this long
(`tests/test_definitions.py` checks it against the code):

```json
{"container_config": {"resources": {"requests": {"cpu": "50m", "memory": "768Mi"}, "limits": {"memory": "2Gi"}}, "env": [{"name": "PGPASSWORD", "valueFrom": {"secretKeyRef": {"name": "postgres-app", "key": "password"}}}, {"name": "PG_URI", "value": "postgresql://lagom@postgres-rw:5432/lagom"}, {"name": "LAGOM_R2_ACCESS_KEY_ID", "valueFrom": {"secretKeyRef": {"name": "r2-lake", "key": "ACCESS_KEY_ID"}}}, {"name": "LAGOM_R2_SECRET_ACCESS_KEY", "valueFrom": {"secretKeyRef": {"name": "r2-lake", "key": "ACCESS_SECRET_KEY"}}}, {"name": "LAGOM_R2_ENDPOINT", "valueFrom": {"secretKeyRef": {"name": "r2-lake", "key": "ENDPOINT"}}}, {"name": "DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG", "value": "$(PG_URI)"}, {"name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_ACCESS_KEY_ID", "value": "$(LAGOM_R2_ACCESS_KEY_ID)"}, {"name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_SECRET_ACCESS_KEY", "value": "$(LAGOM_R2_SECRET_ACCESS_KEY)"}, {"name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__ENDPOINT_URL", "value": "$(LAGOM_R2_ENDPOINT)"}, {"name": "LAGOM_LAKE_CATALOG", "value": "ducklake:postgres:$(PG_URI)?sslmode=require"}, {"name": "LAGOM_DUCKDB_MEMORY_LIMIT", "value": "1000MB"}]}, "job_spec_config": {"activeDeadlineSeconds": 3600}}
```

In a local dev lake, with 5 cities, the table is small, and a full refresh is
`dbt build --full-refresh --select fct_conditions_hourly` on the `dev` target
([CONTRIBUTING](../CONTRIBUTING.md#local-development)). The table is rebuilt in one
statement, so a run killed midway leaves the old table.

**Watch the backfill.** The history job loads from 2025-12-01, within 3,000 weighted calls a
day: for 203 cities about 26,900 calls, about nine days. The quota is per IP address, and
prod's steady load is about 5,535 a day, so one budget beside it stays under the daily limit
(10,000); a second history run on the same day, launched by hand, would not. Each run logs
its progress:

```bash
kubectl -n prod logs job/dagster-run-<run-id> | grep -E 'loaded .* rows|remaining:|no request made|memory peak|PASS='
```

The run's Job is deleted an hour after it ends (`ttlSecondsAfterFinished`). The lines the
assets log (`loaded`, `remaining:`, `memory peak`) stay in the run's events in the `dagster`
database, which the UI shows: staging's first live run (2026-11-29) kept its `loaded` line
there after its Job was gone. dbt's `PASS=` line was not among its events. Without the UI,
read them as administrator ([Postgres](#postgres), *Run SQL as administrator*):

```bash
kubectl -n prod exec <postgres-pod> -c postgres -- psql -d dagster -At -c \
  "select timestamp, event::json->>'user_message' from event_logs
   where run_id = '<run-id>' and dagster_event_type is null order by id"
```

`select run_id, status, start_time, end_time from runs where pipeline_name like
'open_meteo%' order by create_timestamp` lists the runs, with their status and times.

`remaining: 14600 requests, 23900.0 weighted calls; waiting for more days: 0 (resource, city)
pairs` falls by about 3,000 calls a day (prod's UI shows it as metadata on the asset
`open_meteo/era5`). It reaches `remaining: 0` when the history has caught up; from then a run
asks for a week at a time, so most daily runs log `0 requests` and `no request made: the models
are not rebuilt`, and the models rebuild about once a week. `dbt source freshness` measures
previous runs and ERA5 by the time of their last load, not by the newest hour, so it passes
during the backfill while the job loads every day, and after it while a load comes at least
every 9 days (warn) or 16 (error); its message says `newest load (a load time, not an hour of
data)`. How far the history has got is `remaining:` and the asset's `watermark`, not the
freshness check. Check every day of the backfill that the figure falls; a run that fails does
not stop the backfill, because the next one resumes from the state.

**What a 429 means.** `OpenMeteoError: forecast (https://api.open-meteo.com/v1/forecast) for
city 'delhi': HTTP 429 after 4 attempts: Daily API request limit exceeded` is the free tier's
10,000 weighted calls a day spent (the quota is per IP address: the node's).
The run fails after the batches it committed, and the next day's resumes. Do not run the job
again that day: each retry spends calls and fails again. A minute or hour limit instead
says so in the reason and clears in minutes; the retry (10, 20 and 40 seconds) usually
outlasts it. Look at the sum of the day's weighted calls, logged by each run
(`loaded 845 rows for forecast (5 requests, 8.5 weighted calls)`), before raising a budget.

**Restart the history.** The progress is dlt's state, saved in the lake with each load, and
it records the day the history started. A run with another `history.since` fails with
`HistoryStateError: previous_runs: its history was started from 2024-02-01, not 2025-12-01 …
tagged lagom/open-meteo-restart=true`. Starting again is a decision (the operator moved the
start to 2025-12-01 on 2026-12-13, ADR-0057's amendment), and it costs the whole backfill's
calls again. It is one run of `open_meteo_history`, launched by hand with the tag
`lagom/open-meteo-restart` set to `true`. That run:

- drops every Open-Meteo table in bronze (forecast, air quality, previous runs, ERA5,
  cities), with dlt's state and schema entries for them, in its first load (dlt's
  `drop_resources` refresh), then loads the history from `history.since` and recreates the
  tables in the code's current shape;
- builds the history models whole (`dbt build --full-refresh`), so `fct_conditions_hourly`
  holds only the hours bronze holds. No `lagom/dbt-full-refresh` tag is needed, nor a larger
  limit: the table then holds that run's load alone (about 200,000 rows in prod);
- leaves the forecast table missing until the next live run. That run asks for air quality
  only at 10:20 and 22:20, because the history's air-quality backfill has already filled the
  table, so the newest air quality (today and the days ahead) is missing until then.

**When.** After the image that changes `history.since` is pinned, and before the next 03:40
UTC: the scheduled history run fails with `HistoryStateError` every day until the restart.
Launch it right after a live run has finished (it starts at :20 of every even hour), so the
history run has the slot before the next one, and away from 06:00 and 18:00 UTC: the `usgs`
run's dashboards build dbt's documentation, which reads the forecast's view. Right after the
08:20 or 20:20 live run is best: the restart takes up to an hour, and the next scheduled live
run, at 10:20 or 22:20, is an air-quality hour.

**How.** On the `open_meteo_history` job page, open the Launchpad, and in *Edit tags* add
`lagom/open-meteo-restart` with the value `true` (the job's own tags, `dagster-k8s/config`
included, stay as they are). Launch. Then launch `open_meteo_live` by hand as soon as the
restart succeeds, so the forecast comes back.

**Check.** The restart's log has `lagom/open-meteo-restart=true: dropping every Open-Meteo
table`, the `remaining:` line (about 23,900 weighted calls left after a full first day), and
dbt's `PASS=` with no error. Then, read-only:

```sql
SELECT min(valid_at), count(*) FROM lake.bronze.open_meteo_previous_runs;  -- 2025-12-01
SELECT min(valid_at) FROM lake.gold.fct_conditions_hourly;                -- 2025-12-01
SELECT column_name FROM information_schema.columns
WHERE table_schema = 'bronze' AND table_name = 'open_meteo_previous_runs'
  AND column_name = 'lead_day';                                            -- no row
```

The next day's scheduled history run must resume (no `HistoryStateError`, `remaining:`
falling). Until the forecast is back, the hourly `source_freshness` fails on
`open_meteo.forecast`, and the lake's verdicts and forecast gold stay those of the last live
run before the restart. **Never repeat the tag once the restart's first load has
committed**: a second restart drops what the first loaded and starts the backfill again. Dagster's *Re-execute* keeps a run's tags, so a re-executed restart is refused before it drops anything (`a restart is never re-executed`): after a failed restart, launch the history job anew from its page, without the tag. If
the restart fails, the queries above say which case it is: a Previous Runs table without
`lead_day` that starts at 2025-12-01 means its first load committed, and the scheduled runs
resume from it. If `fct_conditions_hourly` still starts before 2025-12-01 (the run failed
before its dbt step), launch the history job by hand with `lagom/dbt-full-refresh` set to
`true` instead: during the backfill the run always loads something, so its dbt step runs, and
the table is small enough for the run's normal limit. A table that still has `lead_day` means
nothing was dropped, and the restart is launched again with its tag. Tested against a DuckLake on disk with a SQLite
catalog (`data/orchestration/tests/test_open_meteo_restart.py`), not yet against prod's
Postgres catalog.

**Retention.** `lake_maintenance` deletes the forecast issues older than the retention before
it compacts, and logs `deleted N Open-Meteo forecast rows issued more than 7 days ago`. The
files release when the snapshots that still see the rows expire, 7 days later, so R2 shrinks
a week after the rows go. A second run deletes nothing. `no Open-Meteo forecast table yet`
is the log before the first live run, and is not an error. The same step deletes the hourly
endurance verdicts of those issues from `gold.endurance_verdict_by_issue` and logs `deleted N
endurance verdict rows issued more than 7 days ago (the kept verdicts stay)`:
`gold.endurance_verdict_kept` is
permanent and the step never touches it. `no endurance verdict table yet` is the log before
the first live run that stores verdicts, and is not an error. The compaction, expiry and
cleanup each log `running: CALL ducklake_...` before they start, so after a failure the last
such line names the statement that failed.

**The verdicts of a live run.** A step of `open_meteo_live`, `endurance/verdicts`, between two dbt builds, logs
`judged N hours of M cities, K verdicts stored`, the verdicts by model and level, `wbgt_not_converged:
N hours` and the run's memory peak. It fails, and the alarm calls, if `fct_forecast_hourly` is
empty or a city has no heat region: the dbt step before it has then failed or the city seed is
incomplete, and the tables hold the last good issue. A failed step writes nothing (one
transaction); running the job again stores the issue, and a second run of the same issue changes
no row but `computed_at`. Nothing else is needed after a deploy: the step creates the schema
`endurance` and its two tables on its first run. The read-only role needs no step
for them: its default privileges on the catalog's schema cover what DuckLake creates
([the catalog's read-only role](#the-catalogs-read-only-role)); the first read of the new tables
from a read-only session is not tested yet.

The `dbt build` after the verdict step builds the models over the verdicts
(`fct_endurance_verdict_hourly`, `fct_endurance_window`) and runs
`reconcile_verdicts_vs_forecast`, which returns a row for each city whose verdicts are not of
the forecast's issue, not four for each of its hours, or lack one (city, hour, model, sport). A
failure there means the verdict step stored a different issue than the one gold serves, or a
hole in it: run the job again, and read the test's rows in the step's log. The first run after
the deploy that adds these models creates them, and the `dashboards` job, which draws the
Endurance page from them and from the study's tables, fails at its portal step until they exist: after
the deploy, run `open_meteo_live` and `endurance_study` once before the next `usgs` run.

**Check after a deploy.** In the first live run: the weighted calls it logs against the
formula in the source README (about 345 for 203 cities); each job's duration and
memory peak (the run logs its container's); the backfill's `remaining`; and R2's size, in
Cloudflare, against the 10 GB of the account. Kubernetes stops a run at 25 minutes, and a
history run at an hour (`HISTORY_DEADLINE_SECONDS` in `definitions.py`). A run stopped during
the load keeps its committed batches but never reaches dbt. A full 3,000-call budget took
21 minutes in staging (2026-11-30) and was stopped at 25 in prod (2026-12-01) with three of its
six batches committed: Previous Runs answered in about 5.6 s a request there, against about 1 s
in staging. If a history run reaches the hour, lower `HISTORY_MAX_WEIGHTED_CALLS`. A run longer
than 35 minutes queues the 04:15 maintenance and the 04:20 live run behind it.

## Disaster recovery

Use this procedure after losing or replacing a node. The Git bootstrap and
USGS reload were exercised with the original Postgres pipeline
([ADR-0020](adr/0020-move-to-the-8-gb-node.md)). A full rebuild with DuckLake
still needs a drill. Confirm the sealing and Secure Shell (SSH) keys are
available before provisioning.

1. [Provision the node](#provision-the-node), [join the tailnet](#join-the-tailnet)
   and apply the existing `tag:lagom-node` [policy](#tailscale-acl-and-zero-inbound-ports).
2. [Install k3s](#install-k3s), verify the firewall and add the new
   [kubeconfig context](#operator-kubeconfig).
3. [Install Argo CD](#install-argo-cd) and [restore the sealing key](#sealed-secrets)
   before applying the root Application.
4. Before [handing over](#hand-over-to-argo-cd), choose how each lake
   comes back. To recover the old lake, restore its Postgres catalog and
   retain the files at the paths the catalog records. To reload from USGS
   into a fresh catalog, prepare an empty lake location
   and review both `LAGOM_LAKE_DATA_PATH` and
   `DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__BUCKET_URL` in
   `infra/dagster-prod/values.yaml` together. Ensure the sealed
   `r2-lake` writer and `r2-lake-reader` reader credentials cover that
   location. Preserve the old prod backup archive as a restore source.
   Give the replacement its own [archive destination](../infra/postgres-prod/objectstore.yaml)
   and matching `r2-backups` credential. Review those targets before applying
   the root Application, which enables scheduled writers. A merge to
   `main` reaches both clusters while both reconcile it. During a move,
   stop the old cluster before changing shared settings, or isolate both
   the writers and their heartbeat checks. Use explicit contexts throughout.
5. Verify all Applications are healthy, the Postgres Cluster is
   ready, and prod's runs succeed. Verify dbt reports zero errors,
   reconciliation passes, the [dashboard is published](#the-dashboards-publishing-path)
   and the [heartbeat](#pipeline-heartbeat) comes from the new runs.
6. Verify that [prod Dagster](#operator-uis-behind-cloudflare-access)
   prompts for login. Its tunnel uses the sealed token from Git.

### Retire the old node

**When:** first power it off in the Hetzner Console to stop its jobs and pings.
Power off is reversible. After the new cluster is operational, wait
**24 hours**, in which the Healthchecks.io check must stay *up*, with every
ping from the new node. Delete only after that.

**What to remove**, in this order:

1. **Hetzner — the server.** Turn off its delete and rebuild protection, then
   delete it, together with its primary IPv4 and IPv6 (Hetzner offers to
   delete them with the server; nothing else uses them).
2. **Hetzner — its firewall.** Open *Firewalls* and check *Resources*: delete
   the firewall only if the old server was its only resource. If the new node
   uses the same firewall, keep it.
3. **Tailscale.** *Machines →* `<old-node-name>` *→ Remove*.
4. **The operator's kubeconfig** — the old cluster's context, cluster and
   credential, then make the new one current:

   ```bash
   kubectl config delete-context <old-node-name>
   kubectl config delete-cluster <old-node-name>
   kubectl config delete-user <old-node-name>
   kubectl config use-context <node-name>
   ```

5. **The operator's `known_hosts`:** `ssh-keygen -R <old-node-name>`.

Check only the expected node remains in the Hetzner Console, Tailscale
and `kubectl config get-contexts`. Verify the new cluster still serves prod.
