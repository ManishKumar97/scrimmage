# scrimmage cert

`scrimmage cert` makes the certificates for a control server that a service in a container reaches over TLS.

## Usage

```text
usage: scrimmage cert [-h] [--ip ADDRESS] [--name HOST] --out OUT
                      [--days DAYS]
```

## Description

It writes three files into a new folder, mode `0700`, and refuses a folder that exists.
The authority's key exists only while the command runs and is discarded once the server certificate is signed, so no file can sign another name.
It needs the `cert` extra, `pip install "scrimmage[cert]"`; without it the command says so and exits 2.
It makes no model call and no connection, so it costs $0.
Making new certificates means running the command again, then restarting the runner and the service.

## Options

| Option | Default | Description |
|---|---|---|
| `-h`, `--help` | | Print the usage and the options, then exit 0. |
| `--ip ADDRESS` | none | An IP address the service reaches the control server at. Repeat it for more. Given none, the certificate vouches for names alone. |
| `--name HOST` | none | A host name the service reaches the control server by. Repeat it for more. Give both `--ip` and `--name`, as the [Docker setup](../../agents/docker.md) does. |
| `--out OUT` | required | A new folder for the three files. |
| `--days DAYS` | `30` | How long the certificates are valid, from 1 to 397. |

Give at least one `--ip` or `--name`.
The authority is limited to the names and addresses you give and their subdomains.

## Arguments

None.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The three files were written. |
| 2 | No name or address, a name or address a certificate cannot carry, a `--days` outside 1 to 397, a folder that exists or cannot be written, or the extra is not installed. |

## Examples

### Make the certificates for Docker

```text
$ scrimmage cert --ip 172.17.0.1 --name host.docker.internal --out .scrimmage-cert
scrimmage cert: wrote /home/me/shop/.scrimmage-cert/ca.pem, /home/me/shop/.scrimmage-cert/server.pem and /home/me/shop/.scrimmage-cert/server.key, valid 30 days
the service's environment (in a container, SCRIMMAGE_CONTROL_CA is the path where ca.pem is mounted there):
  SCRIMMAGE_CONTROL_URL=https://host.docker.internal:<port>
  SCRIMMAGE_CONTROL_CA=/home/me/shop/.scrimmage-cert/ca.pem
the [agent] table of scrimmage.toml (absolute paths, so it works from any folder):
  control_tls = {cert = "/home/me/shop/.scrimmage-cert/server.pem", key = "/home/me/shop/.scrimmage-cert/server.key"}
```

Fill in `<port>` yourself.
The three files:

| File | Mode | What |
|---|---|---|
| `ca.pem` | 0644 | The authority's certificate. The service names it in `SCRIMMAGE_CONTROL_CA`. |
| `server.pem` | 0644 | The control server's certificate, with each `--name` as a DNS name and each `--ip` as an IP address. |
| `server.key` | 0600 | Its private key. |

### Forget the address

```text
$ scrimmage cert --out x
scrimmage: give at least one --ip or --name
$ echo $?
2
```

## Files and network

It writes `ca.pem`, `server.pem` and `server.key` into the folder you name, and reads nothing.
It makes no connection.
See [Security](../../security.md) for how the control server uses them.

## See also

- [A service in Docker Compose](../../agents/docker.md) uses the certificates for a service in a container.
- [A service in Kubernetes](../../agents/kubernetes-secrets.md) makes them once per test namespace.
- [An agent inside a web service](../../agents/service.md) explains the control server.
