# Secrets and the certificate in Kubernetes

This page makes the token Secret, the control server's certificate and the Secrets that hold them for [A service in Kubernetes](kubernetes.md).

## The token and the key in a Kubernetes pod

In a pod, give the token and the control key to Scrimmage as files from a Secret volume, never as `env` with `secretKeyRef`.
An environment variable is inherited by every program the agent starts, and `kubectl exec <pod> -- env` shows it.
A service with `SCRIMMAGE_TOKEN` in its environment stops, and the runner reads `SCRIMMAGE_TOKEN_FILE` only.

```yaml
securityContext:
  runAsUser: 10001
  runAsNonRoot: true
  fsGroup: 10001
containers:
  - name: agent
    env:
      - {name: SCRIMMAGE_TOKEN_FILE, value: /run/scrimmage/token/token}
    volumeMounts:
      - {name: token, mountPath: /run/scrimmage/token, readOnly: true}
volumes:
  - {name: token, secret: {secretName: scrimmage-token, defaultMode: 0400}}
```

The kubelet writes a Secret file as root, with the pod's `fsGroup` as its group and mode `440`, and `token` is a link to `..data/token`.
Scrimmage still reads a plain file you own with mode `600` first.
When the path is a Secret volume's link, it reads the file only if all of these hold:

- the path is the kubelet's own link, `token -> ..data/token`, and `..data` is a link to a folder of the same directory; a link to anywhere else is refused;
- the process is not root;
- root owns the file;
- the file's group is one of the process's groups, which `fsGroup` adds;
- the mode has no bit for others, none to write and none to run: `400` or `440`;
- the volume is mounted read-only.

Each refusal names the setting that fixes it: `securityContext.fsGroup`, `runAsUser` and `runAsNonRoot: true`, or the volume's `defaultMode`.
A plain file owned by another user, and a plain file of mode `640`, are still refused.

## The token

Make the token Secret from standard input, so the token is on no command line and in no file:

```bash
python3 -c "import secrets; print(secrets.token_hex(32), end='')" \
  | kubectl create secret generic scrimmage-token -n $NS --from-file=token=/dev/stdin
```

## The certificate

Make the certificate with [`scrimmage cert`](../reference/cli/scrimmage-cert.md), as for Docker, once per test namespace, on the machine that applies the manifests.
It names the three names the agent's pods may reach the runner by: `scrimmage`, which `SCRIMMAGE_CONTROL_URL` holds, and its two longer forms.

```bash
NS=my-test
rm -rf .scrimmage-cert
scrimmage cert --name scrimmage --name scrimmage.$NS.svc --name scrimmage.$NS.svc.cluster.local \
  --days 1 --out .scrimmage-cert && \
kubectl create secret tls scrimmage-control-tls -n $NS \
  --cert .scrimmage-cert/server.pem --key .scrimmage-cert/server.key && \
kubectl create secret generic scrimmage-ca-cert -n $NS --from-file=ca.crt=.scrimmage-cert/ca.pem
rm -rf .scrimmage-cert
```

The first `rm -rf` clears an old folder, which `scrimmage cert` would refuse.
The `&&` stops at the first command that fails, so no Secret is made from files that were not written.
The last `rm -rf` is a line of its own, so the key is removed even when a create fails.
The block is safe to paste into a shell; it never exits it.
It is tested as written.

`scrimmage-control-tls` holds `tls.crt` and `tls.key` for the runner, and `scrimmage-ca-cert` holds only `ca.crt` for the agent.
No key is ever in the agent's pod.

- The authority's key is never written: `scrimmage cert` drops it once the server certificate is signed, so nothing in or out of the cluster can sign another control certificate.
- The authority is limited to the three names given and the names under them, and it excludes every IP address, so it is good for this namespace only.
- The server's key passes through the machine that runs `scrimmage cert`, in a folder only you can read, and through the API call of `kubectl create secret`.
  The last `rm -rf` removes it from the machine, whatever the creates did.

### When the certificate expires

`--days 1` because a Job runs one test, and the certificate is good for 24 hours.

- A runner that starts with an expired certificate exits 2 at its start, naming `control_tls`.
- A test that outlives the 24 hours has every new handshake with the runner refused.

To make a new one:

1. Delete the two Secrets: `kubectl delete secret scrimmage-control-tls scrimmage-ca-cert -n $NS`.
2. Run the certificate block above again, all of it.
3. Restart the agent's pods: `kubectl rollout restart deployment/acme-agent -n $NS`.
   A new certificate comes from a new authority, and the SDK reads `SCRIMMAGE_CONTROL_CA` once, at its start.

`kubectl create` refuses a Secret that exists, so the delete comes first.

## With cert-manager

A team that already runs cert-manager, the CNCF project many clusters issue certificates with, can make the same two Secrets with it instead.
The agent and the Job read the same two Secrets either way, so no other manifest changes.

The authority and its Issuer live in a namespace of their own, `scrimmage-pki`, made once per cluster.
cert-manager signs every request an Issuer gets, so an Issuer in the test's namespace would sign for the control name for anyone who can make a `Certificate` there.

??? example "pki-authority.yaml"

    ```yaml
    --8<-- "tests/k8s/pki-authority.yaml"
    ```

One certificate per test namespace, with `NAMESPACE` filled in:

??? example "pki-control.yaml"

    ```yaml
    --8<-- "tests/k8s/pki-control.yaml"
    ```

Copy its Secret into the test's namespace as the same two Secrets.

```bash
SOURCE="secret/scrimmage-control-$NS -n scrimmage-pki"
kubectl create secret generic scrimmage-control-tls -n $NS \
  --from-file=tls.crt=<(kubectl get $SOURCE -o jsonpath='{.data.tls\.crt}' | base64 -d) \
  --from-file=tls.key=<(kubectl get $SOURCE -o jsonpath='{.data.tls\.key}' | base64 -d)
kubectl create secret generic scrimmage-ca-cert -n $NS \
  --from-file=ca.crt=<(kubectl get $SOURCE -o jsonpath='{.data.ca\.crt}' | base64 -d)
```

The key passes through a pipe, never a file.
The authority lives 5 years and keeps its key, so a renewed server certificate never changes what the agent trusts.
Its name constraint permits `scrimmage`, `svc` and `cluster.local`, so unlike the default it covers every namespace; [Security](../security.md#with-cert-manager) says what follows.
