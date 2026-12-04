# An agent inside a web service

This page is split into a guide and a reference.

- [An agent inside a web service](agents/service.md) covers starting the service or attaching to one, workers, and work outside any request.
- [The service protocol](reference/service-protocol.md) covers the probe, the version rule, the clock, the ping, the setup request, each run and the `503` codes.
- [The service keys](reference/config/service.md) lists every setting that goes with `service`.
- [Placeholders](reference/config/placeholders.md) covers `{question}`, `{session}`, `{port}` and `${NAME}`.
- [A service in Docker Compose](agents/docker.md) and [A service in Kubernetes](agents/kubernetes.md) cover a service in a container.
