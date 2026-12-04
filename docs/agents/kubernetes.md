# A service in Kubernetes

This page runs an agent's web service as a Deployment and the runner as a Job in a cluster; how to start the service and its settings are on [An agent inside a web service](service.md).
The token, the control key and the certificate are on [Secrets and the certificate in Kubernetes](kubernetes-secrets.md).

## In Kubernetes

In a cluster, the runner runs as a Job, and the service runs as a Deployment of two replicas behind a Service.
Every secret arrives as a Secret volume.
The files below are tested on kind, the Kubernetes project's own test cluster, with the example service.
They are the same on a production cluster.

1. One namespace holds the test, and enforces the Pod Security `restricted` standard.
2. `scrimmage cert` makes the control server's certificate, and `kubectl create secret` stores it in two Secrets.
3. A Secret, `scrimmage-token`, holds the token.
4. The agent runs as the Deployment `acme-agent`, two replicas of `uvicorn --workers 2`, behind the Service `acme-agent` on port 8000.
5. The runner runs as the Job `scrimmage-test`, behind the Service `scrimmage` on port 7700.
   It writes its records to a volume claim, `scrimmage-records`.
6. NetworkPolicies deny everything in the namespace, then allow the agent to reach the runner on 7700, the runner to reach the agent on 8000, the agent to reach the model, and every pod to reach cluster DNS.
7. The agent's pods reach the runner at `https://scrimmage:7700`, and the runner reaches the agent at `http://acme-agent:8000/chat`.

The cluster needs two things:

- a network plugin that enforces NetworkPolicy, such as Calico, which the files are tested with;
- a storage class for the records: `records-pvc.yaml` names `standard`, kind's local-path class, which is for tests only, and a production cluster names a CSI class, such as the EBS one.

`TAG` in an image name stands for your image's tag, and `NAMESPACE` for the test's namespace.
`imagePullPolicy: Never` runs only an image already on the node; use your registry's policy instead.
Each file opens under the step that uses it, by its name.

### The namespace and the accounts

??? example "namespace.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/namespace.yaml"
    ```

None of the accounts has a Role, and no pod gets an API token: the runner never calls the Kubernetes API, and a pod needs no rights to mount a Secret.

??? example "service-accounts.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/service-accounts.yaml"
    ```

### The Secrets

Make the token and the two certificate Secrets first, as [Secrets and the certificate in Kubernetes](kubernetes-secrets.md) shows.

### The records volume, the Services and the policies

The records outlive the Job's pod on the claim, and are read back by the reader pod below.
Records hold your test's data: delete the claim when you are done with them.

??? example "records-pvc.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/records-pvc.yaml"
    ```

??? example "services.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/services.yaml"
    ```

??? example "network-policies.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/network-policies.yaml"
    ```

The policies name a `fake-model`, a stand-in for the model provider in the namespace.
With a real provider, replace the two agent-to-model policies as their comment says.

### The agent

??? example "agent.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/agent.yaml"
    ```

### The agent without `scrimmage-run`

A Deployment that keeps its own `command` sets `PYTHONPATH` instead, as in [Start it without `scrimmage-run`](service.md#start-it-without-scrimmage-run).
This file is `agent.yaml` with that one change, and the same test passes against it.
Read the path from your own image with `docker run --rm <image> scrimmage path`.

??? example "agent-pythonpath.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/agent-pythonpath.yaml"
    ```

### The Job and its file

The Job's file is the ConfigMap `scrimmage-config`.
`control` is the runner pod's own address, from the downward API, and the Service `scrimmage` points at it.
The pod's address is removed from the records, as is any `${NAME}` value of 8 characters or more.

??? example "scrimmage.toml"

    ```toml title="scrimmage.toml"
    --8<-- "tests/k8s/scrimmage.toml"
    ```

`--records` puts the records folder inside the volume, not beside the read-only file.

??? example "runner-job.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/runner-job.yaml"
    ```

`backoffLimit: 0` means the cluster never starts the test a second time: a failed test ends the Job as `Failed`, with one pod.

### Run it

```bash
kubectl apply --server-side -n $NS -f service-accounts.yaml -f records-pvc.yaml \
  -f services.yaml -f network-policies.yaml
kubectl create configmap scrimmage-config -n $NS --from-file=scrimmage.toml
kubectl apply --server-side -n $NS -f agent.yaml
kubectl rollout status deployment/acme-agent -n $NS
kubectl apply --server-side -n $NS -f runner-job.yaml
POD="pod -n $NS -l batch.kubernetes.io/job-name=scrimmage-test"
EXIT='{.items[0].status.containerStatuses[0].state.terminated.exitCode}'
for i in $(seq 360); do   # up to 30 minutes
  kubectl get $POD -o jsonpath="$EXIT" | grep -q . && break; sleep 5
done
kubectl get $POD -o jsonpath="$EXIT"     # 0, 2 or 3, as scrimmage test exits; empty if still running
```

Read the exit code from the pod's status, as above, and the result from the records.
`kubectl logs` mixes any line the runner writes on stderr, such as its waiting message, into its stdout, so it is for a person to read, never for a program.
The loop gives up after 30 minutes, so a pod that never ends, such as one whose image is missing, does not hang it.

### Read the records

The reader pod mounts the records volume read-only and runs nothing else.
It reads the records after the Job and its pod are deleted, too.

??? example "reader.yaml"

    ```yaml
    --8<-- "tests/k8s/manifests/reader.yaml"
    ```

```bash
kubectl apply --server-side -n $NS -f reader.yaml
kubectl exec -n $NS reader -- ls /records/scrimmage-runs
kubectl exec -n $NS reader -- scrimmage show /records/scrimmage-runs/<folder>
kubectl exec -n $NS reader -- cat /records/scrimmage-runs/<folder>/result.json
```

Each run's summary names the pod that served it in `claimed_by`, and both digests of its plan, as [a service run's summary line](../reference/json/records.md#a-service-runs-summary-line) says.

### When the agent cannot reach the runner

Each case below is tested in the kind cluster with the manifests above and one fault.
Each ends the Job's pod with exit 3 after 30 s of asking, the default, which `ready_timeout` sets.

| The fault | The hint the pod ends with |
|---|---|
| The agent's egress policy to the runner allows nothing | The timeout's hint, which [the ping](../reference/service-protocol.md#the-ping) shows |
| The Service `scrimmage` has a selector that matches no pod | The same timeout's hint |
| The same Service, in a namespace with no NetworkPolicy | The refused hint: `nothing listens there, as when a Kubernetes Service has no ready endpoints; check that the Service's selector matches this runner's pod` |
| No Service named `scrimmage` in the namespace | The name's hint: `the name scrimmage does not resolve where the service runs; check the host in SCRIMMAGE_CONTROL_URL and that the Service is in the service's namespace` |

A Service with no endpoints shows as a timeout here, not as a refusal.
With no endpoint, kube-proxy never translates the Service's address to a pod's, so the agent's egress policies, which allow only named pods, drop the packet before kube-proxy can refuse it.
Without an egress policy the same Service refuses the connection, and the hint names its selector.

In each case, the runner prints its waiting line once, sends no setup request and no run, and writes no record and no `result.json` to the volume.
The message is the last line of the pod's log, since there is no result to read.

A policy that cuts the agent off from the runner in the middle of a test does not stop it.
Calico checks a policy against each new connection, and every control request is a new connection, so the cut takes effect at the next request.
The run inside its request at that moment gets a reply from the service, but cannot send its last batch, so it ends `infrastructure error` with `incomplete` true in its summary.
That reply holds no answer: the run's next model call needs a budget hold from the runner, which cannot be reached, so the call is refused as `control_unreachable`.
The hold of the call that was in flight stays, so the runner warns that the run ended still holding part of the budget.
Each later run's claim fails, its gate answers `503 plan-unavailable`, and it ends `infrastructure error` too, after up to 10 s of waiting for the claim.
No run after the cut ends with a result.
The test ends with exit 3, and `result.json` says how many runs were sent and how few were claimed, in `runs_sent` and `claims_received`.
