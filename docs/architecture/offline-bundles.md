# Offline Bundles

A bundle is a tarball of installers, carried to a box that cannot fetch them
itself. This page is the arrangement between that box and the build that
answers it. Each end's own half sits in its module:

- `src/dotfiles/create_bundle.py` builds a bundle.
- `src/dotfiles/offline_bundle.py` verifies and unpacks one.
- `src/dotfiles/bundle_requests.py` asks for one on the box, and serves one from the build.
- `src/dotfiles/bundle_service.py` makes every HTTP call between them.
- `src/dotfiles/paths.py` classifies where an archive lands.
- `src/dotfiles/providers/bundle.py` is the manifest the two programs agree on.

`docs/reference/support/corporate.md` is the runbook for a box behind a
restricted network: what to type there, in order.

## The bundle service answers each restricted box's request with one build

The restricted box does not reach GitHub. A bundle service sits where a network
is. It takes the box's request, starts one build for it, and passes the finished
bundle back. Everything here follows from those facts and one more: the box is
read-only with respect to everything it reaches. So the channel back is narrow
enough to describe in a sentence. It is one request document, carrying a
screened status.

```text
  RESTRICTED BOX                BUNDLE SERVICE               BUILD
  bundle request                                             bundle serve

  status, screened by
  the redaction gate
  signed POST {base} ─────────▶ mints a UUIDv7 id,
                                starts one build ──────────▶ GET {base}/{id}/document
                                                             bundle create --against
                                                              <the request's status>
  held GET {base}/{id} ◀──────▶ queued, building,            listens on /record,
                                ready ◀───────────────────── /archive, /received
  GET {base}/{id}/archive ◀──── passed through ◀──────────── 200 or 206, with Range
  verify size and sha256
  POST {base}/{id}/received ──▶ collected ─────────────────▶ exits 0
  stage, then install
```

Each bundle is planned against the box as it stands. The request carries the
box's status, and the build leaves out everything already current there. Nothing
is stored between requests: the build exits once the box confirms, and the next
request starts another.

*Rejected:* a shared file server that both ends read and write. Writing a file
there wakes no reader. So the box needs a push hook to start a builder, and a
scheduled pass to answer each lost push. Each file has its writer on one machine
and its deleter on the other. A bundle then stays until a sweep removes it.

## Each item is routed to the bundle or the network, so one apply converges the box

The restricted box is only partly blocked, and its config says which part:
`[network] blocked` lists the hosts it refuses. `src/dotfiles/routing.py` reads
the list once per run, from the deployed config or, on a first apply, from the
trust copy the symlink stage will deploy.

Every item reaches two kinds of host, and they are routed apart. The version
check asks one and the download fetches from another. A release tool on this
network asks `api.github.com` for its newest version and takes its bytes from the
bundle, because only the asset hosts are blocked. So it is measured against
upstream and installed from what the bundle carries. An item whose download
reaches no blocked host installs from the network, exactly as on an open one.

`registry.Provider.hosts` is the one answer to which hosts an item reaches. The
routing reads it, and so does `dotfiles network check` when it names the items a
declared host affects. A second table of hosts would let the two disagree about
one item.

*Rejected:* one `--offline` switch for the whole run. It sent every provider to
the bundle, so apt was never asked what was behind and no plugin was pulled,
though both answer on this network. Converging the box took a second, networked
apply that skipped the resources reaching blocked hosts.

`--offline` keeps the list, and asks no bundle service unless `--request-bundle`
is given. Where the list is empty or absent, it counts every host as blocked,
which is the only reading available to a box that names nothing its network
refuses.

## The apply unpacks; `bundle stage` is for looking first

An apply that routes any item to the bundle stages the newest archive it finds
for this machine. It skips the unpacking only when that archive is already among
the staged directories. So the next apply takes up whatever bundle arrived, by
any route.

With no archive anywhere the run goes on. Everything the network serves still
installs. Where the apply may ask the bundle service, it asks for what the
bundle would have supplied. Otherwise each such item gets a row naming its
blocked host and the bundle it needs. The one exception is `--offline` with an
empty or absent list and no request, where nothing could install, so the run
refuses before measuring.

`bundle stage` unpacks without installing anything, which is what `bundle check`
and `bundle show` read. Reach for it to see what a bundle covers before letting
it change the machine, or to unpack a tarball carried across by hand from a path
the search does not reach.

A newer archive staged on top does not discard what is under it.
`src/dotfiles/providers/__init__.py` reads the stack newest first, so an older
full bundle still supplies everything a sparse one on top of it left out.

The read verbs stage nothing — a `check` that unpacked a tarball would be
writing. They say so instead: `plan --offline` and `check --offline` warn when an
archive on disk is newer than what they measured against.

## A box names one bundle service, and signs every call with its own secret

`[bundle_service]` in `~/.config/dotfiles/config.toml` names the service. Base's
copy of that file names none, so a box that applies base alone asks nothing.

```toml
[bundle_service]
url = "https://<service>/api/v1/bundle-requests"
request_bundle_when_blocked_items_are_behind = true
```

`url` is the base that every call is under. The flag lets an apply ask on its
own, as the last section below says. `dotfiles config show` reports what each
key resolved to. When `config.toml` still holds a `[remote]` table from the
file-server exchange, dotfiles warns and names its replacement. That warning
never fails an apply, a check or `dotfiles tool-sets check`.

The secret sits at `~/.local/state/dotfiles/bundle-service-secret`, mode 0600.
`dotfiles bundle secret set` writes it from a pipe, or from a prompt that does
not echo, and takes no value as an argument. It refuses a secret shorter than
`MINIMUM_SECRET_BYTES` in `src/dotfiles/bundle_service.py`.
The service holds the same secret under the box's `machine:` name. That store is
the source. The box's register row restores the file from it, never from a
backup. A backup would be a second place to rotate the secret.

`dotfiles network check` reads the service with one signed `GET {base}`, and
reports it as accepted, refused or unreached. A refused or unreached service
exits 3. Nothing else calls the service outside a request. `dotfiles check`
never does, because a box behind a monitored egress that calls out on an
interval reads as a beacon.

## What travels back is packages, toolchains, and nothing else

Nothing written on a firewalled machine travels back, and that is the arrangement
this cuts through. The status inside a request document is the single hole in
that seam. It stays narrow because the code narrows it, not because somebody
reads each one before it goes.

Two guards stand in front of it, and `src/dotfiles/publishing.py` is the account
of both — why an allowlist rather than a denylist, why a row carrying an
identifying name is withheld rather than the whole document refused, and why the
trust coordinate decides which names count. `dotfiles bundle request --dry-run`
prints the document after both guards, and sends nothing.

## For go, cargo and winget the bundler is the only verifier

Four sections stage a GitHub asset — `github_releases`, `go_tools`,
`cargo_packages` and `winget_packages` — and `create_bundle.verify_against_upstream`
checks each download against the digest its release published. Only the first is
checked again when it installs. `providers/gotool.py`, `providers/cargo.py` and
`providers/winget.py` open what a bundle staged and install it, so a machine
unpacking a bundle takes those bytes on the builder's word.

That is why all four declare `checksum:` even though the field gates an install
for only one. `catalog.CHECKSUM_STATES` carries the vocabulary and what the
declaration is measured against; the decision recorded here is that a section
whose only verifier is the builder still declares, because an asset nobody can
verify is worth counting wherever it is staged.

The bundle's own `checksums.txt` cannot stand in for it. That file records the
digest of the file that was downloaded, and for an extracted binary or a repacked
tarball the downloaded file is not what the bundle carries.

## An apply asks for what is behind, and installs it in the same run

An apply runs the box's half itself, between its measure pass and its walk. It
asks for the entries `packages.bundle_need` names: blocked items missing or
behind that no staged bundle carries. Once the bundle is staged it measures
those resources again, so the same run installs them. It asks where
`request_bundle_when_blocked_items_are_behind` is on or `--request-bundle` is
given, and `--offline` alone never asks. `bundle request` is the same half with
no apply around it.

**The apply never fails when a request ends without a bundle.** The run warns
with the ending's line and `ask again: dotfiles bundle request`, then installs
the rest. Each item that the bundle would have carried keeps its row. That row
names the blocked host. A missing secret, an unreached service and a refused
signature end the same way. `bundle request` alone prints the same lines and
exits 1.

**Timings.** `src/dotfiles/bundle_requests.py` declares both limits.

| Limit | The box stops waiting with |
| --- | --- |
| `QUEUED_LIMIT_SECONDS` | `no run started for request <id> within <QUEUED_LIMIT_SECONDS> minutes` |
| `READY_DEADLINE_SECONDS` | `request <id> was not ready within <READY_DEADLINE_SECONDS> minutes` |

Each state read is held with RFC 7240's `Prefer: wait`, up to
`HELD_POLL_SECONDS`. When a transport error, a 502 or a 503 cuts a state read,
the download or the receipt, the box tries again after each wait in
`POLL_RETRY_BACKOFF_SECONDS`. Both are in `src/dotfiles/bundle_service.py`. A
cut download resumes with `Range` from the last byte written. The download takes
its final name only once it matches its record's size and sha256. A mismatch
deletes it and ends the request unconfirmed. When the service never hears the
receipt, the box warns and keeps the bundle. The build then counts the finished
transfer as collected at its window.

**What goes wrong, and what each end says.**

- *The service is unreached, or refuses the signature.* The box names the host
  or the refusal. A refused `created` reads as clock skew, given in seconds
  against the service's `Date`.
- *No build starts.* The request stays queued past `QUEUED_LIMIT_SECONDS`. That
  means a full queue or a stopped service. The box stops waiting.
- *One entry cannot be staged.* Upstream may rename an asset, publish a checksum
  that does not match, or cut a release that will not resolve. The build then
  leaves that entry out and builds the rest. `bundle.json` records it under
  `unstaged` with the reason. The box prints the reason, and the entry's row
  repeats it until a later bundle carries it.
- *The build fails.* The build fails when it stages none of the entries, or when
  the request document fails its check. The request reads `failed` with the
  error and the build log's last lines, and the box prints both. The failed
  request is not retried. A refused document's error ends with the box's
  dotfiles version and the build's, each as that side reports it.
- *The build's checkout does not declare an entry.* `bundle create --entry`
  refuses the name. The box sees that as a failed request. The usual cause is a
  build checkout behind the box's, and both commits are in the build's log.
- *A newer request from the same machine.* The service supersedes the older one
  and stops its build. That requester reports that a newer request took its
  place.
- *The box cannot use the ready state.* The box refuses a record that names a
  path, no digest, or another machine. It refuses before it writes anything
  under that name.

`--entry` scopes a build to the named entries plus uv. The
rest of the plan is recorded as `left_out` rather than in `current`, because
`current` means measured on the target and these were only not asked for. A
scoped bundle is sparse, so it never becomes the base a stack reads through.

## `bundle serve` reads one request, builds it, serves it, and exits

`dotfiles bundle serve` is what a service starts for each request. The service
passes `--request-url` as `{base}/{id}/document`. `--bearer-token-file` names the
file that holds the credential for that one read. `--listen` takes `:8080` or
`host:8080`. `--collect-within` bounds how long it serves. `bundle serve --help`
prints its default.

The service checks each request document against
`schemas/bundle-request.schema.json` when the box sends it. It answers 400
`malformed-request` to one the schema refuses. The build reads
`{id, machine, document}` and checks again what it builds from, as input from
another machine. It checks each top-level field, the profile, and the status's
version, machine and required keys. It also checks `written_by`, because the
build names a file after it. When a field it leaves unchecked is malformed, such
as a finding's shape, the build fails.
`test_each_fact_the_hand_written_schemas_copy_is_what_the_python_owning_it_holds`
pins each copied name, pattern and required list to the schema. It builds with the id as the bundle's `request`,
then listens. It listens only once the build has ended, so a refused connection
means the build is still running.

| Route | Answer |
| --- | --- |
| `GET /record` | 200 and the bundle record. 409 and `{error, log_tail}` where the build failed |
| `GET /archive` | 200, or 206 for one `Range`, as `application/gzip` with `Cache-Control: no-store`. 416 for a range past the end |
| `POST /received` | 204, and the build exits 0. 409 where the build failed |

A service maps what `/record` answers onto the request's state:

| `/record` answers | The request reads |
| --- | --- |
| a refused connection, or nothing | `building` |
| 200 | `ready`, with the record and the archive's path |
| 409 | `failed`, with `error` and `log_tail` |

A failed build exits 1 once its 409 has been read, so the service keeps the text
from that first read. When `--collect-within` passes, the build exits 0 if one
transfer sent the archive's last byte. When the confirm is lost on the way back,
the bundle was still delivered. Where no transfer finished, the build exits 1.
It deletes its archive as it exits.

Each build writes a run record under the verb `build`, and its event log holds
the build's whole debug stream. Both stay where the build ran, so a build in a
throwaway container leaves only its console lines, in that container's output.

- *Rejected:* exiting once the last byte is sent. The build's network can go
  before the bytes clear the proxies between it and the box, so the box confirms
  instead.
- *Rejected:* serving a failed build's 409 until `--collect-within`. That holds a
  build for half an hour after a failure, where one write on the service keeps
  the text.

## The bundle service protocol signs each call per machine under RFC 9421

A bundle service takes a box's request over HTTP, builds one bundle for it, and
serves that bundle until the box confirms it arrived. dotfiles publishes the
protocol as the JSON Schemas below, under `schemas/`. Any server that answers the
calls below with those documents is a bundle service.

| Document | Schema | Written by | Read by |
| --- | --- | --- | --- |
| request | `bundle-request.schema.json` | the box | the build, whole |
| request state | `bundle-request-state.schema.json` | the service | the box |
| bundle record | `bundle-record.schema.json` | the build | the service passes it through, and the box verifies the archive against it |
| signature vector | `bundle-request-signature-vector.schema.json` | `task schemas:write`, from the signer | every signer and verifier |

Each schema holds its examples in its own `examples` keyword. Whoever copies a
schema file copies its examples with it. Tests of a server send the request
example and check each answer against the schemas.
`tests/reference_bundle_service.py` is one such server, built from the schemas.
The tests run it with the real `bundle serve` as its build.

**The calls.** Every box call is under one configured base URL, such as
`https://<service>/api/v1/bundle-requests`.

| Call | Caller | Answer |
| --- | --- | --- |
| `POST {base}` | the box, with a request document | 202, `{id, state}`, and `Location: {base}/{id}` |
| `GET {base}` | the box | 200, this machine's live requests, zero or one |
| `GET {base}/{id}` | the box | 200, the request state, held up to RFC 7240's `Prefer: wait`, at most 25 s |
| `GET {base}/{id}/archive` | the box | 200 or 206, the archive, resumable with `Range`, with `Cache-Control: no-store` |
| `POST {base}/{id}/received` | the box, once it has verified the archive | 204, and the request reads `collected` |
| `GET {base}/{id}/document` | the build | 200, `{id, machine, document}`, under a credential the service gives the build |

The service answers a refused call with `{"error": "<refusal>", "detail": "..."}`.
The box prints both fields. The service mints each request's id as a UUIDv7, so
the request document carries none. The build learns the id from the document
call and writes it into the bundle's `bundle.json` as `request`. A state moves
one way:

```text
queued ──▶ building ──▶ ready ──▶ collected
   │           │           │
   └───────────┴───────────┴──▶ failed | superseded
```

A `ready` answer carries the record and the archive's path. A `failed` answer
carries the error and the build log's last lines. A newer request from the same
machine supersedes the one before it.

**Every box call carries an RFC 9421 HMAC-SHA256 signature, keyed per machine.**
The key id is the profile's `machine:`, and the service holds one secret for each.
A call to the request POST looks like this:

```http
POST /api/v1/bundle-requests HTTP/1.1
Content-Digest: sha-256=:ODLu8JdNZ59nxAHnmm3yQ+0hYwJnZRwQiRTEZ3hRSH0=:
Signature-Input: req=("@method" "@path" "content-digest");created=1764790000;keyid="example-workstation";alg="hmac-sha256"
Signature: req=:ExByXqB4qp1471m1vzy229gL8c7axreX+OWHc6j4PO4=:
```

The signature is the HMAC of the signature base below. Its lines are joined by
LF, with no LF after the last:

```text
"@method": POST
"@path": /api/v1/bundle-requests
"content-digest": sha-256=:ODLu8JdNZ59nxAHnmm3yQ+0hYwJnZRwQiRTEZ3hRSH0=:
"@signature-params": ("@method" "@path" "content-digest");created=1764790000;keyid="example-workstation";alg="hmac-sha256"
```

- A GET covers `@method` and `@path`. Every POST also covers `content-digest`,
  the RFC 9530 sha-256 of its body, even when the body is empty.
- The key is the secret file's bytes with surrounding ASCII whitespace removed.
  When `openssl rand -base64 48` wrote the file, its 64 characters are the key.
  The newline after them is no part of it.
- The service's clock and `created` may differ by 300 s at most.

**A verifier runs its checks in one order, and refuses on the first that fails.**
The vectors name each refusal as this table does.

| Refusal | Status | The call |
| --- | --- | --- |
| `malformed-signature` | 401 | cannot be read as one signature, in any of the cases listed below the table |
| `uncovered-component` | 401 | leaves `@method` or `@path` uncovered, or is a POST leaving `content-digest` uncovered |
| `keyid-not-a-machine-name` | 401 | names a `keyid` that fails the profile's machine-name pattern |
| `created-stale` | 401 | was signed more than 300 s before the service's clock |
| `created-future` | 401 | was signed more than 300 s after it |
| `unknown-keyid` | 401 | names a `keyid` that names no signer file |
| `secret-too-short` | 401 | names a machine whose secret is under 32 bytes, an empty one included |
| `signature-mismatch` | 401 | carries a signature that differs from the HMAC under its machine's secret |
| `digest-mismatch` | 401 | carries a body that is not the one its signed `Content-Digest` names |
| `machine-mismatch` | 403 | is signed by one machine and carries a request document naming another |

A call is `malformed-signature` in each of these cases:

- `Signature-Input` or `Signature` is missing, or does not parse as RFC 8941.
- The two headers do not carry exactly one signature, under one label.
- The signature has no `keyid` string or no `created` integer.
- It names an `alg` other than `hmac-sha256`.
- It covers one component twice.
- It covers a derived component other than `@method` and `@path`.
- It covers a header that the call does not carry.
- It covers a value that is not ASCII.

Each vector row that fails two checks expects the earlier refusal, so the vectors
pin the order as well as the reasons. The order guards the signers directory. A `keyid` of `../../../../dev/null` fails
the pattern before any file is read. Read anyway, it would yield an empty key,
and anyone can compute an HMAC under an empty key. The service reads only a name
that the signers directory lists, and refuses a short secret for the same reason.

**The signature vectors are the decision table that every implementation passes.**
`src/dotfiles/bundle_request_signature_vectors.py` signs each row with the signer
in `src/dotfiles/bundle_service.py`, and `task schemas:write` writes the rows into
the vector schema. `tests/install/test_bundle_service.py` signs each vector again
and runs the verifier over it against a real signers directory. Another
language's implementation passes on two counts. Its signer reproduces each
vector's headers byte for byte. Its verifier reaches each vector's verdict. The
signer also reproduces RFC 9421's own HMAC example, Appendix B.2.5.

When a network intercepts TLS, it sees only signatures. Each one is bound to one
method, path, body digest and five-minute window. The secret never crosses it.

- *Rejected:* an OAuth client per box through client credentials. Its secret
  crosses the intercepting proxy on every token request.
- *Rejected:* `private_key_jwt` client authentication. No secret travels, but the
  access token does, and a captured token replays until it expires.
- *Rejected:* headers of dotfiles' own naming. RFC 9421 names the same facts, and
  a stranger's server checks it with any RFC 9421 library.

## The automatic leg is off by default

`request_bundle_when_blocked_items_are_behind` lets an apply ask the bundle
service with nothing typed. It defaults to false. A run's record never travels,
so no setting sends one.

The restricted network is what decides it: the fault worth avoiding there is a
machine reaching a server nobody pointed it at. `src/dotfiles/bundle_requests.py`
records what the setting gates. An overlay turns it on for a box that cannot
download what its network blocks.

## Related

- [Restricted Networks](../reference/support/corporate.md) — the runbook for a box behind one, in order
- [Observability](observability.md) — the interchange document this all rides on
- [GitHub Releases](github-releases.md) — how the assets a bundle carries are named
- [Management Interface](management-interface.md) — the verbs, and what `task` keeps for itself
