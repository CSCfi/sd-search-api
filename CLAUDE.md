# CLAUDE.md

A **FastAPI** app implementing **Beacon V2** over Postgres + OpenSearch. It is **deployment-agnostic**: every
deployment-specific behaviour is captured in a `Domain`, and the generic machinery (router, lifespan, load/sync,
ontology resolution) is built from it. Bigpicture (pathology image search) is the only deployment so far.

## Commands

```bash
tox                                  # ruff format+lint, mypy, pytest (tests/unit/ only)
tox -e ruff | -e mypy | -e pytest
.venv/bin/pytest tests/unit/path/test_x.py::test_name -x

DEPLOYMENT_TYPE=Bigpicture uvicorn search_api.main:app --reload   # or: sd_search_api

# --build is required: without it `up` reuses the existing cscfi/sd-search-api image and the server runs stale code.
docker compose --env-file tests/integration/.env --profile dev up --build

# Admin CLI. The first positional is the deployment, and everything under it acts on that deployment's own stores
# (each has its own database); `snomed` sits beside the deployments, one Snowstorm being shared by all.
uv run python scripts/admin.py Bigpicture load <dir> --sync     # a directory
uv run python scripts/admin.py Bigpicture fetch --sync          # the submit API instead
uv run python scripts/admin.py Bigpicture sync                  # only documents pending sync
uv run python scripts/admin.py Bigpicture index generate        # writes the mapping file only
uv run python scripts/admin.py Bigpicture index create|recreate # recreate marks docs pending: sync after
uv run python scripts/admin.py Bigpicture index update          # adds new fields in place; refuses others
uv run python scripts/admin.py Bigpicture index user            # OPENSEARCH_USER, as OPENSEARCH_ADMIN_USER
uv run python scripts/admin.py Bigpicture clear|recreate        # docs+terms+logs+marker / both stores
uv run python scripts/admin.py Bigpicture delete <document>     # one doc+logs, e.g. an image
uv run python scripts/admin.py Bigpicture delete-set <set>      # one document set's docs+logs, e.g. withdrawn
uv run python scripts/admin.py Bigpicture refresh snomed|send   # cached preferred terms
uv run python scripts/admin.py snomed import --release-file <SnomedCT_*.zip>   # hours; shared Snowstorm
```

`load` and `fetch` are one loop over two sources: same flags, one shared resume point. Either loads only what
changed; `--full` forgets that and loads everything, `reset` forgets it without loading, `--dry-run` reads it and
writes nothing, so it is a validation pass. `load` infers whether `<dir>` is one dataset directory or a parent of
several, and takes the Crypt4GH key from configuration. `clear`, `recreate` and `index recreate` are refused in prod.

## Architecture

```
search_api/
├── api/
│   ├── {admin,auth,beacon,jwk,opensearch}/   # generic routers and services
│   └── bigpicture/     # everything Bigpicture-specific, nowhere else:
│       ├── domain.py models.py ai.py opensearch.py local.py remote.py   # its two DocumentSources
│       ├── extract/    # XML in, one document per image out: models.py refs.py values.py version.py document.py
│       ├── config/     # hand-edited fields/scopes YAML
│       ├── index/      # GENERATED mapping (`index generate` writes it)
│       └── schemas/    # XSDs, one directory per metadata standard version (2.0/, 3.0/)
├── services/
│   ├── ontology/       # service.py registrations.py snomed.py send.py term_cache.py values.py
│   │   └── cache/      # one whole small ontology in memory
│   ├── fetch.py        # DocumentSource (ABC) + SdSubmitFetchClient
│   └── auth.py access_token.py oidc_metadata.py load.py sync.py poller.py value_counts.py validate.py
├── database/           # every line of SQL, one module per table: repository.py models.py document.py
│   │                   #   document_log.py terms_cache.py ontology_cache.py load.py
│   └── schema/         # create.sql grant.sql drop.sql
├── utils/ (crypt dir token xml)  ai/  conf.py  exceptions.py  main.py
```

**All Postgres lives in `database/`**, and nothing else does; where a service needs stubbing it declares a
`Protocol` the concrete class satisfies structurally.

### `Domain` (`api/domain.py`) — the deployment seam

`main.py` picks a deployment by `DEPLOYMENT_TYPE`, looks it up in `api/deployments.py` `DOMAINS`, and builds
`make_beacon_router(domain)` + `make_lifespan(domain)`; the admin router mounts only when `ADMIN_KEY` is set. A new
deployment is a new `Domain` in `DOMAINS` (see `bigpicture/domain.py`). Besides the index name, beacon metadata,
filtering terms/scopes, `replace_concepts` and `document_set_id_field` (what makes documents a *document set*, loaded, replaced and deleted together: a Bigpicture dataset's images), it carries `local_source` / `remote_source` (`DocumentSource | None`
— the `load` and `fetch` commands; `None` means that command has nothing to do), one `beacon_service_factory` for
the **query-less** service behind `/status`, `/health`, `/values`, `/suggestions`, `/ai/filters` and
`ValueCountsUpdater`, and `query_endpoints: Sequence[BeaconQueryEndpoint]`, one per entity endpoint (`/datasets`,
`/images`) with its `path`, its own service factory and `result_sets_response_model`; each endpoint needs its own
service because each has a different result shape. The `Domain`'s `ai_assistant_description` is the persona behind
`POST /ai/filters` (only under `FEATURE_AI`). **The model only recommends filters**: the route returns the
interpretation and the filters and runs no query, so the model never sees a record; the client shows the filters and
the user runs them through `/datasets` or `/images`. **A query may edit the current filters** sent with it, and the
response gives every filter that results: the model gives only the filters it adds or changes, and a field with no
value to remove its filter, and the code keeps the rest, so it cannot drop or alter them; `answerable` is `false`, with the current
filters unchanged, when the query cannot be expressed as filters. **A keyword or ontology value must be in the index**, so a
client can select it among `/values`: the model finds values with a `get_values(field_id, text,
include_descendants)` tool (`ai/services.py`), built on the very code behind `/suggestions`
(`services/field_values.py`), and its answer is checked against `/values` and sent back to correct otherwise. An
ontology value comes back as its concept id; a name the ontology knows the concept by, such as a synonym, is
resolved as a query resolves it, and with `includeDescendantTerms` a broader concept is replaced by its listed
descendants, since a client must be able to display every value. A `requestedScope` shows the model only the fields
indexed for it, since a filter on any other field would constrain nothing there. A model that never gives a valid
answer gets the current filters unchanged and a fixed explanation, as for a query no filter can express, so a `503` means that the
model's server could not be reached or answered with an HTTP error, or that a store the model's tools read failed.
`make_lifespan` builds one term cache per ontology into `app.state.ontology_term_services` and one `app.state.beacon_service`; routes must read **that** instance, since
value counts are cached in a dict on it and filled in the background, so a per-request one would start empty.

### Load path

**Postgres is primary.** `document` holds `id`, `payload` (JSONB, already in OpenSearch shape), `modified_at`,
`synced_at` and `set_id` (the document set's id, indexed, so a set's rows are found without reading every payload; the payload
carries it too, in the field OpenSearch matches); `LoadService` stores extracted documents, skipping any not newer than what is stored. `synced_at IS
NULL` is pending, and `SyncService` bulk-indexes those rows and stamps them, re-pushes included. It stamps only
a row still at the version it read (`xmin`), so a row written during the sync stays pending for the next one.

**`DocumentSource` (ABC, `services/fetch.py`) is the whole of what generic code knows about reading**: `read(root,
marker)`, an async generator yielding one `DocumentSet` at a time — the set's id, the marker reached once its
documents are stored, the set's `modified_at`, and the documents. **The date belongs to the set** (a Bigpicture
dataset), not to its documents, which have none: it tells one version of a set from another, and `store_documents`
writes it on every row of the set. `_read_documents` in `scripts/admin.py` is one loop over both sources; it
reads no configuration and does not know a set came from a dataset directory or a submission.

**A `DocumentSet` holds every document of the set**, so **a republished set replaces its documents**: after storing a
set, a stored document of it (by `Domain.document_set_id_field`) that the new version lacks is deleted from Postgres,
with its log rows (`LoadService.store_document_set`).
Only one older than the set's `modified_at` goes, so reading an older version again deletes nothing. A sync never sees a
deleted row, so **the sync deletes it from OpenSearch**: before indexing a set's pending documents, it deletes the
set's indexed documents whose ids Postgres no longer has, and a failure leaves them pending, so the next sync retries. A source takes the set's id from its documents with `document_set_id`, which
refuses documents of several sets, so the id and the value the deletes match always agree. A withdrawn set is removed
by `delete-set <document_set>`, one document by `delete <document>`.

- `BigpictureLocalSource` walks the tree, one unit per dataset directory, and **dates every dataset before parsing
  any**: that orders them oldest first, skips one outside the period without reading its XML, and keeps one dataset
  in memory rather than the whole tree. That date is the set's.
- `BigpictureRemoteSource` yields one unit per published submission, and **the archive is read by the very code
  that reads a directory** (an fsspec `ZipFileSystem` handed to `extract_dataset_documents`), so the two cannot
  drift. A zip entry's date is when the archive was built, so the set is dated by the submission's publication
  date instead, and it asks from `_FETCH_OVERLAP` before its marker.
- **The resume point is an opaque marker, not a date** (`database/load.py`, one upserted row), passed straight back
  to the source. Nothing moves it backwards: a fetched submission in the overlap gets the marker it was read from.
  A marker is written once a set with another marker is read, since every set with it is then stored, and the last
  one after the run. A failed run is not repeated whole: the next one resumes after the last marker written, and
  re-reads only the sets stored after it and the one that failed. `--full` deletes the marker before loading, so an
  interrupted full load leaves none and the next load is a full one too.
- A fetch **signs a token per request** (`utils/token.py`, `private_key_jwt`, `exp` 60 s) and carries no `kid`, so
  a receiver rotating a key tries each; `GET /jwk` publishes the public key, so the *server* needs the signing key
  configured, not only `fetch`.

`ExtractedDocument` separates **`values`** (top level) from **`groups`** (one `OpenSearchGroup` per nested-group
item, which rejects a value belonging to another group). A field's indexed path is exactly `<nested_group>.<id>`,
and a dot in either part is rejected. **Scope** partitions documents rather than filtering them, so it is indexed
at the root under `SCOPE_FIELD`; a load drops a value of a field not declaring the document's scope, with a
`WARNING`, before resolving any concept. A field declaring `requires` (`observation_type`) is indexed only together
with one of the fields it lists, so after resolution it is dropped from an item left with none of them. **Extraction
reaches no database** — what a load could not make sense of rides out on `logs` and becomes `document_log` rows,
replaced on every reload.

### Bigpicture extraction (`api/bigpicture/extract/`)

`extract_dataset_documents(root, fs, keys)` reads one dataset directory's six `METADATA/*.xml` files — `dataset`
(id, title, description), `image` (ids, slide mappings), `policy` (scope), `sample` (biological beings, cases,
specimens, blocks), `staining`, and `observation` (diagnoses and findings, the only optional one).
`dataset_files(fs, root)` resolves the same six paths alone (plain or `.c4gh`), so `local.py` can date a dataset
without reading it. **The dataset's `METADATA_STANDARD` picks the XML schemas** every one of the six files is
validated against (`extract/version.py`, one `schemas/<version>/` directory per supported version), so it is read
before anything is validated and an unsupported version is a `UserException`. Only validation is version-aware:
3.0 adds `BIGPICTURE_NODE` and `LANDING_PAGE_REF` to the dataset, drops the observation's `ANNOTATION_REF` and
restricts an image to one `IMAGE_OF`, none of which is indexed, so one extraction path serves both versions.
`scope` is the part of the policy's `type_of_dataset` before the `/`. Every `CODE_ATTRIBUTE`
contributes the pair `(CODE, MEANING)`, the meaning being the fallback when the code is no concept id; a value
whose scheme is not the field's ontology is dropped with an error, and an **`ontologyOrValue`** field takes its
code in precedence over free text, so `<id>_other` is filled only when no code was read. Fields and filtering
terms are declared in `config/fields.yaml` (loaded by `api/fields.py`), and the index mapping is generated from
them; an `ontology`/`ontologyOrValue` field may declare an `ontologyRestriction` (`concept_ids` +
`include_descendants`), which is deployment config and excluded from the API.

### Routes (`api/beacon/routes.py`, built by `make_beacon_router(domain)`)

| Endpoint | Description |
|---|---|
| `GET /info` `/filtering_terms` `/filtering_scopes` | metadata, filter definitions |
| `POST /datasets` `/images` | Beacon V2 search: images aggregated into datasets / one per image |
| `POST /ai/filters` | filters recommended for a natural-language query (gated by `FEATURE_AI`) |
| `GET /filtering_terms/{field_id}/values` `/suggestions` | values with counts; autocomplete |
| `GET /status` | documents indexed and pending, total and per scope, last sync time |
| `GET /health` | both stores answer; a `503` names the one that did not |
| `GET /jwk` | the public key this deployment signs fetches with |

`values`/`suggestions` accept `scope=<id>`; omitting it does not filter, and a scope the field does not declare is
a `400`. `AuthMiddleware` requires a session outside `PUBLIC_PATHS` — hence `/health` and `/info` anonymous,
`/status` a `401`. `/admin` is gated by `ADMIN_KEY`; `POST /admin/caches/reload` pushes a write to a running server.

### Auth (`api/auth/routes.py`, `services/{auth,access_token,oidc_metadata}.py`, `api/middlewares.py`)

**The session is the LS AAI access token itself**, nothing minted: `/callback` (idpyoidc `RPHandler`, code + PKCE)
puts it in the `access_token` cookie (`HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age` = `expires_in`, 1 h), so
the UI's nginx can forward it unchanged as a bearer token to Dataset-on-Demand. A login's state (PKCE verifier,
nonce) lives in `RPHandler`'s memory from `/login` to its callback, which drops it **however it ends**.

`AuthMiddleware` takes the token from that cookie (parsed leniently, as Starlette's `request.cookies` is:
`SimpleCookie` stops at the first cookie it deems invalid, losing ours behind another's) or `Authorization: Bearer`
and **validates it locally** against the issuer's JWKS, never by introspection: asymmetric `alg` only (refusing HS256
and `none` before any lookup), `typ` `at+jwt` (RFC 9068 — what keeps out ID and refresh tokens signed with the very
same key), a `kid`, `iss` equal to the **discovered** issuer (LS AAI's has a trailing slash), `aud` containing
`OIDC_CLIENT_ID`, `exp` and `sub`. A cached key is checked on the event loop; only a fetch goes to a thread. An
unknown `kid`, or a cached key set that cannot be used, refetches the keys **at most once a minute**, since anyone can
name a key; within that minute it is a `503`, not a `401`, since it may be a key just rotated in. Keys or discovery
unreachable or unusable (an HTML error page, JSON that is no key set) are a `503` as well, so a client does not loop
through `/refresh` and `/login`. `/callback` and `/refresh` run **the middleware's own validator before setting the
cookie**, so a provider issuing tokens this API rejects (audience, `typ`, issuer) is a logged `503` at login, not a
login whose every call is a `401`.

**The refresh token rides to every path** (cookie `Path=/`, `Max-Age` from its unverified `exp`, about a month), so
**`AuthMiddleware` renews a session inline**: a protected request whose access token is missing or invalid but which
carries the refresh cookie is redeemed, served as the renewed token's user, and its response, whatever its status,
sets both new cookies (rendered by `set_session_cookies`, its no-cache headers replacing the response's own). A
returning user is answered in one round trip, not after a `401` and a `/refresh`. A redemption goes to the token
endpoint directly with httpx, not through `RPHandler`, whose login state is in-process memory and gone after a
restart or on another replica, and **resets both cookies, since LS AAI rotates the refresh token**. A spent or
expired one is `invalid_grant` (LS AAI says `invalid_token`), answered `401` **leaving the cookies alone**: they are
shared by every tab, and the tab that lost a refresh race would otherwise delete the ones the winner was just given.
**Any other refusal from the token endpoint** — the client's credentials or permissions — **is logged and a `503`**,
so a misconfiguration cannot pass for every session expiring.

**A refresh token is redeemed once** (`AuthServiceHandler.refresh_shared`, used by the middleware and `POST
/refresh` alike): the requests a page sends at once, from every tab, carry the same one, so they await one task, and
its result is handed to any request presenting that token for 30 s after (`REFRESH_REUSE_WINDOW`); a failure is not
kept. **That is in-process only**, which holds while the deployment is one replica of one uvicorn process; with more,
a request losing the race gets a `401` and the client falls back to `/refresh`. The cookie used to be scoped to
`/refresh`, so a browser may send two: `refresh_token_from_cookies` takes the one expiring latest, the last on a tie
(the `Path=/` one, browsers listing longer paths first); nothing deletes the old cookie, which is left to expire. **`DELETE /refresh` revokes the refresh token** at the discovered `revocation_endpoint` (RFC
7009) and clears both cookies; the UI calls it before `/logout`. It is always a `204`: a failed revocation is only
logged, since the session must still end in the browser.

`POST /refresh` stays as the client's fallback: a `401`, one `POST /refresh` at a time across tabs, a retry, and a
retry again before a refresh `401` counts as logged out. LS AAI issues no refresh token unless `offline_access` is requested, hence its
place in the default `OIDC_SCOPE`. `tests/integration/mockauth.py` issues tokens shaped like LS AAI's: an `at+jwt`
access token, and a JWT refresh token that is replaced on every use and refused once spent, without revoking the one
that replaced it.

**Every request but `/health` is audited** (`AuditMiddleware`, `utils/log.py`, ported from metadata-submitter):
the outermost added middleware writes one `http.request` record to the `audit` logger, with the method, path,
route, status and the `user_id` `AuthMiddleware` sets, `null` when unauthenticated. The logger's level is fixed and
it does not propagate; its values are quoted as JSON and the message comes last, so request data cannot forge a
line or a field; an unhandled exception is recorded as the `500` Starlette's error middleware sends. Never record a
query string, request body, token or client address. `LOG_FORMAT` (`TEXT` or `JSON`, `utils/log.py`) sets the format
of every log, the audit log's too; `sd_search_api` starts uvicorn with `log_config=None`, so its lines go through
the root logger, and `access_log=False`, since the audit log records every request without the client address.

### Query path

`register_query_route(endpoint)` registers `/datasets` and `/images` from one handler; they differ only in which
`BeaconQueryService` answers (by the endpoint's path) and which response model wraps the result. Ontology filters
resolve first through `prepare_ontology_filter` (expanding to descendants on `includeDescendantTerms`, keeping only
those the field's term cache lists, so a broad concept cannot outgrow one query); the filter `type` then picks a
builder in `api/opensearch/clauses.py` — `text` → match, `controlledValue`/`keyword` → term(s),
`ontology`/`ontologyOrValue` → term, `iso8601Range` → range in days. **Record granularity is paged** by Beacon
`pagination`: `skip` counts pages, not records, and `limit` defaults to `0`, which returns every record, unlike the
spec's 10. `numTotalResults` counts every match. A `/datasets` page is a page of datasets, each with all its matching images.

- **A filter only constrains the scopes its field is indexed for**, so `_get_query_clause` emits one `should`
  branch per scope when any filter is scope-specific: filtering on clinical-only `diagnosis` leaves non-clinical
  documents untouched rather than excluding them all.
- Filters over several fields combine with `build_or_clause`; **every filter on one nested group lands in a single
  nested query**, so it must hold for the very item that matched.
- **Value counts are document counts**: a bucket inside a `nested` aggregation counts items, so a `reverse_nested`
  sub-aggregation climbs back to documents. `ValueCountsUpdater` refills them when `max(synced_at)` moves, so a
  document bulk-indexed without a sync leaves the counts stale.

### Ontologies (`services/ontology/`)

`OntologyService` (ABC) abstracts one ontology. **Shape and membership are separate questions**: `is_well_formed`
answers from the value alone and never asks the ontology, `is_known` asks it. `is_concept_id_prefix` is shape-only
too: only a term it accepts is matched against concept ids by prefix in `/suggestions`, so "c" matches no SEND code. Beside them sit `get_preferred_terms`,
`is_retired`, `replacement_concept_id` and the template methods `prepare_ontology_filter` and
`is_within_restriction`; a provider implements only `_find_concept_ids`, `_find_descendant_ids` and
`_is_within_restriction`, and **every one is registered in `registrations.py`**, imported for the side effect.
`build_snomed_ecl` turns an `ontologyRestriction` into ECL, so a restriction and the expression for it never drift.

`resolve_concept_ids` tries the cheapest source first: **(1)** a value shaped like a concept id is taken as given
(an id absent from the ontology is absent from the index too); **(2)** a preferred term cached for the field,
covering every concept actually indexed, including ones outside the `ontologyRestriction`; **(3)** the provider's
hook. Unresolved values survive the prepared filter only for `ontologyOrValue`. **A load resolves through the same
cascade** (`ontology/values.py`), so a value indexed and a value searched for reach the same concept: the source's
code is kept when the ontology has it, and only otherwise is the **meaning** beside it resolved — one match a
`WARNING`, none an `ERROR`, and several an `ERROR` too unless the field's `ontologyRestriction` picks out exactly
one. An `ontologyOrValue` field's **free text is resolved too**, as a meaning without a code: naming one allowed
concept, it is indexed as that concept, since a search for the text would resolve to it; otherwise it stays in
`<id>_other`. A retired concept is then substituted, which buys reach rather than a name: retiring one strips its
relationships, so no subtree query reaches a document citing it.

**A load enforces the `ontologyRestriction`** as well as resolving through it: a concept outside the field's part
of the ontology is dropped with an `ERROR` rather than indexed. A restriction is answered by walking **up** from
the concept — SNOMED filters one ECL query by the concept id, the cached ontology walks parent ids in memory —
since a concept's ancestry is small whatever the restricted subtree costs to materialise; a retired concept passes,
having no relationships left to place it. A concept **already in the term cache skips both the membership and the
restriction check**, which is what keeps a reload off the network, so *tightening a restriction in `fields.yaml`
takes effect only once that cache is cleared*.

`SnomedService` wraps Snowstorm (`SNOWSTORM_URL`, branch `"MAIN"`), which always returns its best match — so a
value is accepted only if it **is** one of the concept's descriptions. `ontology/cache/` holds one whole small flat
ontology (SEND) in memory instead, re-fetching only on `refresh send`. `term_cache.py` maps `(ontology_id,
field_id, concept_id)` → preferred term, and **every ontology has one**: the part a field uses, behind `/values`.

### Caches, index, configuration

`UpdatedPoller` (`services/poller.py`) is the one reload loop every cache shares, each being filled from a store
another process writes: it reads `updated_at` **before** the refresh, so a write landing during it is seen by the
next poll, and records it only after the refresh **succeeds**. `specimen`/`staining`/`observation` are **nested**;
code fields are `keyword`; `age_at_extraction` is an `integer_range` of days. Text fields use the built-in
`english` analyzer, so the generated index needs no `settings`; changing it requires a recreate and reload.
`build_match_clause` sets `minimum_should_match` to `2<75%`, so a two-word query behaves like `and` — the `or`
default would match on one word, far too broad given that results are never ranked.

Settings (`conf.py`) are mostly **required** — no hardcoded host/db/password. Defaults: `POSTGRES_PORT=5432`,
`POSTGRES_USER=sd_search_api`, `POSTGRES_ADMIN_USER=sd_search_admin` (only `recreate` connects as it),
`POSTGRES_POOL_{MIN_SIZE=2,MAX_SIZE=10,MAX_LIFETIME=3600,TIMEOUT=5}`, `OPENSEARCH_PORT=9200`,
`OPENSEARCH_USER=sd_search_api` (server and admin CLI alike; every right on `<Domain.opensearch_index>*`, plus
cluster health and bulk, given by `index user`), `OPENSEARCH_ADMIN_USER=admin` (only `index user` connects as it),
`OPENSEARCH_VERIFY_CERTS=true`, `OPENSEARCH_CA_CERTS=None`, `DEPLOYMENT_ENV=dev`,
`{TERM,ONTOLOGY,VALUE_COUNT}_CACHE_REFRESH=300`, `FEATURE_AI=false`, `ADMIN_KEY=None`, `OIDC_SECURE_COOKIE=true`,
`OIDC_SCOPE="openid profile email offline_access"`, `LOG_FORMAT=TEXT`. There is **one class per source**, since a `BaseSettings` validates every field it declares:
bundled, a `load <dir>` would demand submit API settings it never uses. **The server pools its Postgres connections
and nothing else does** (`database/repository.py`): with no pool open, `get_connection()` connects directly.

## Tests

`tests/` mirrors the package. `tests/unit/` is what `tox` runs and needs nothing external; `tests/integration/`
needs Postgres and OpenSearch (`tests/integration/.env` is a working config set).
The Bigpicture XML fixtures sit under `tests/files/bigpicture/xml/<version>/<dataset>/`, one directory per metadata
standard version beside the schemas, and `tests/utils/bigpicture.py` is the one place their paths and accessions are
written down; `tests/integration/bigpicture.py` checks and deletes what loading them stores. **A read takes one
dataset directory or a parent of several, never a parent of parents**, so a test loading every dataset loads each
version directory in turn.
Integration `conftest.py` gives `bp_opensearch_docs` (override with inline documents) and `bp_opensearch_index` (a
`bp-image-index-test-<uuid>`, so runs are isolated). `@pytest.mark.requires_snowstorm` is skipped by
`SKIP_SNOWSTORM_TESTS=true`, set in CI, which cannot reach the internal-only Snowstorm, while
`@pytest.mark.requires_submit` is **probed**: skipped when `SD_SUBMIT_API_URL` answers nothing or `404`, so a
submitter that stopped authenticating fails rather than skipping.
