# Offline Bundles

A bundle is a tarball of installers, carried to a box that cannot fetch them
itself. This page is the arrangement between the two machines. Each end's own
half sits in its module: `src/dotfiles/create_bundle.py` builds one,
`src/dotfiles/offline_bundle.py` fetches and unpacks it, `src/dotfiles/paths.py`
classifies where it lands, and `src/dotfiles/providers/bundle.py` is the manifest
the two programs agree on.

`docs/reference/support/corporate.md` is the runbook. It carries both ends in
order: what to type where the network is, and what to type at the blocked box.

## Two machines and one exchange

The connected box has a network. The restricted box does not reach GitHub.
Everything here follows from those two facts and a third: the restricted box is
read-only with respect to the fleet, so the channel back has to be narrow enough
to describe in a sentence.

```text
  CONNECTED BOX                                  RESTRICTED BOX

  status download ──┐                     ┌── status show   packages, toolchains
        (pull)      │                     │        │
                    │                     │        ▼
                    │                     │   redaction gate ── withholds the row,
                    ▼                     │        │            refuses the rest
  bundle create --against <status>        └── status upload
        │                                          ▲
        │  resolve upstream for every item         │
        │  omit what the status already has ───────┘
        ▼        record it in bundle.json
  bundle upload ──────────────┐
                              ▼
                        bundle download   confirm, sha256, into the cache
                              │
                              ▼
                        apply --offline   unpacks the newest archive into
                                          staged/<archive name>/, then reads
                                          across the whole stack
```

Each round is planned against the last. The blocked box publishes what it has,
the builder leaves out everything already current, and the next bundle is
smaller than the one before it. A box that has never published gets everything.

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

`--offline` keeps the list and contacts no remote. Where the list is empty or
absent, it counts every host as blocked, which is the only reading available to
a box that names nothing its network refuses.

## The apply unpacks; `bundle stage` is for looking first

An apply that routes any item to the bundle stages the newest archive it finds
for this machine. It skips the unpacking only when that archive is already among
the staged directories. So downloading and applying is the whole sequence, and a
bundle fetched to replace an out-of-date one takes effect on the next run.

With no archive anywhere the run goes on. Everything the network serves still
installs. An apply that may ask a builder asks for what the bundle would have
supplied. Otherwise each such item gets a row naming its blocked host and the
bundle it needs. The one exception is `--offline` with an empty or absent list
and no request, where nothing could install, so the run refuses before measuring.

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

## A machine declares its transport, and every call runs with stdin closed

A machine names a transport program and its argv templates in
`~/.config/dotfiles/config.toml`. `src/dotfiles/remote.py` holds the keys, and
why that table stays a document rather than a program.

Write each template with whatever flag makes the program answer without a
terminal. Nothing here can supply one — `src/dotfiles/effects.py` closes stdin
for every child it runs. `ifiles` refuses an unconfirmed delete on closed stdin,
so a `delete` template written without `--force` leaves retention reported and
never performed.

## What travels back is packages, toolchains, and nothing else

Nothing written on a firewalled machine travels back, and that is the arrangement
this cuts through. The status document is the single hole in that seam. It stays narrow
because the code narrows it, not because somebody reads each one before it goes.

Two guards stand in front of it, and `src/dotfiles/publishing.py` is the account
of both — why an allowlist rather than a denylist, why a row carrying an
identifying name is withheld rather than the whole document refused, and why the
trust coordinate decides which names count.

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

## A restricted box requests its own bundle, and a builder answers on the same server

A request and its two answers live in `<root>/requests/<manifest>/`, and
`src/dotfiles/bundle_requests.py` owns their shapes.

**A signed push starts the builder, and a scheduled pass answers what a push
missed.** FileBrowser Quantum offers no upload hook, so uploading a request wakes
nothing. The box follows the upload with one POST to `[remote].request_hook_url`.
The body is `{"request": "<id>"}`, signed as GitHub signs a webhook: HMAC-SHA256 in
`X-Hub-Signature-256`. Whatever answers at that URL starts one pass of `bundle serve
--once`, so no process waits between requests. A scheduled pass of the same command
answers a request whose push was lost. `src/dotfiles/request_hook.py` owns the push.

A box behind a monitored egress pushes once per real request, because a repeating
call reads as a beacon. So nothing retries a push, and `dotfiles check` never sends
one. `dotfiles remote check` sends one no-op, `{"request": ""}`, when a person asks.
It starts nothing and names a wrong secret.

The secret sits in a 0600 file under the tool's state directory. `dotfiles remote
hook-secret set` writes it from a pipe or a prompt that does not echo, and it takes
no value as an argument. The required-files register lists it for restricted boxes
and keeps it out of the safekeep block, because the hook's own secret store is the
source and a backup would be a second place to rotate it.

A missing or refused secret never fails an apply. The request is already on the
server, so the run says the push did not start a builder and stops waiting at once.
The apply installs the rest, and `bundle download` collects the bundle once the
scheduled pass has answered.

*Rejected:* a watcher polling the shelf from a long-lived process. It was one more
thing to keep alive on one box, and it kept failing unnoticed once its server moved.

An apply runs the restricted box's half itself, between its measure pass and its
walk. It asks for the entries `packages.bundle_need` names: blocked items missing
or behind that no staged bundle carries. Once the bundle is staged it measures
those resources again, so the same run installs them. It asks where
`request_bundle_when_blocked_items_are_behind` is on or `--request-bundle` is
given, and `--offline` alone never asks. `bundle request` is the same half with
no apply around it.

```text
  RESTRICTED BOX          REMOTE <root>/            BUILDER
  bundle request          (m = manifest)            bundle serve --once

  probe
  status upload ────────→ status/m/<file>
  write request ────────→ requests/m/<id>.json
  signed push of <id> ──────────────────────────→  one pass starts
                          requests/m/<id>.json ◀─── read, newest
                                                    per box, older
                                                    deleted
                          <id>.building.json ◀───── acknowledge
                          status/m/<file> ────────→ download
                                                    bundle create
                                                     --against <file>
                                                     --entry ...
                          bundles/m/<archive> ◀──── upload, with a
                                                    record naming <id>
                          <id>.json, .building ◀─── delete
  poll ◀───────────────── record naming <id>
  download, verify,
  stage
```

**Who writes and who deletes.**

| File | Written by | Deleted by |
| --- | --- | --- |
| `<id>.json`, the request | restricted box | builder, after the upload, or when a newer request from the same box supersedes it |
| `<id>.building.json` | builder, before it starts | builder, with the request or on failure |
| `<id>.failed.json` | builder, when a build fails | builder, when a newer request from the same box supersedes it |

An id is `<UTC stamp>-<box>`, where the box is the discriminator a status
filename carries. The request names the exact status file, its machine, CPU,
dotfiles commit and entries. Naming the file is what keeps two boxes sharing a
manifest apart, which `--against latest` refuses to guess. The bundle's
`bundle.json` carries `request`, and that field is how the waiting box knows the
bundle is its own.

**Timings.** The box polls on the interval `src/dotfiles/bundle_requests.py`
declares. A pass started in a fresh container acknowledges about 20 seconds after
its push, a cold `uv` cache included, well inside `ACKNOWLEDGE_DEADLINE_SECONDS`.
With no acknowledgement by then no builder started, so the requester stops waiting
there. An acknowledged build gets until `REQUEST_TIMEOUT_SECONDS`. Either way the
request stays in place, so the scheduled pass still answers it and `bundle download`
collects the result.

**What goes wrong, and what each end says.**

- *No builder starts.* The push is lost or refused, or what it started never
  acknowledges. The requester says so and stops, and the apply installs the rest.
  The scheduled pass answers the request.
- *One entry cannot be staged.* An asset upstream renamed, a checksum that does
  not match, a release that will not resolve: the builder leaves that entry out
  and builds the rest. `bundle.json` records it under `unstaged` with the reason.
  The requester prints the reason, and the entry's row on the box repeats it
  until a later bundle carries it.
- *The build fails.* Nothing asked for could be staged, or uv, the wheelhouse or
  the status could not be read. The builder writes `<id>.failed.json` with the
  error and the tail of the build's log, and the requester prints both and
  stops. The failed request is not retried. The box's next request supersedes it.
- *The bundle uploads and the cleanup does not.* A bundle naming the request
  answers before any marker does, so the requester takes it. The builder logs the
  request it could not remove, and a later pass builds it once more.
- *An entry the builder's checkout does not declare.* `bundle create --entry`
  refuses the name, which arrives as a failed marker. The usual cause is a builder
  checkout behind the requester's, and both commits are in the builder's log.
- *Two boxes share the manifest.* The builder answers each box's newest request.
  A box's later request supersedes only its own earlier one, and that requester
  reports that a newer request took its place.
- *A file on the shelf does not parse.* A request that is not JSON, or whose id
  or status is a path rather than a filename, becomes a failed marker. A marker
  or acknowledgement the requester cannot parse is read again on the next poll.
- *The remote stops answering mid-wait.* The box logs the poll that failed and
  keeps polling. The builder's pass exits non-zero, so whatever started it sees the
  failure.

`--entry` scopes a build to the named entries plus uv and the wheelhouse. The
rest of the plan is recorded as `left_out` rather than in `current`, because
`current` means measured on the target and these were only not asked for. A
scoped bundle is sparse, so it never becomes the base a stack reads through.

Each build writes a run record under the verb `build`, and its event log holds
the build's whole debug stream. A build leaves `latest` on the builder's own last
run. Both live on whatever ran the pass, so a pass in a throwaway container leaves
only its console lines, in that container's output. A pass deletes each archive
once it is uploaded, because a builder's cache outlives the pass.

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

The service mints each request's id as a UUIDv7, so the request document carries
none. The build learns the id from the document call and writes it into the
bundle's `bundle.json` as `request`. A state moves one way:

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

## The automatic legs are off by default

The `[remote]` settings close the loop with nothing typed: fetching a bundle,
publishing a status, and requesting a bundle when blocked items are behind. Each
defaults to false. A run's record never travels, so no setting sends one.

Read that as one decision. The restricted network is what decides it: the fault worth avoiding there is a machine reaching a server nobody
pointed it at. Each leg's module records what its own setting gates —
`src/dotfiles/reconcile.py`, `src/dotfiles/commands/status.py` and
`src/dotfiles/bundle_requests.py`.

The nonfleet config turns the request on, because the box it serves cannot
download what its network blocks. The rest stay off there too.

## Related

- [Restricted Networks](../reference/support/corporate.md) — the runbook for both ends, in order
- [Observability](observability.md) — the interchange document this all rides on
- [GitHub Releases](github-releases.md) — how the assets a bundle carries are named
- [Management Interface](management-interface.md) — the verbs, and what `task` keeps for itself
