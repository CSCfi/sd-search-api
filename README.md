# SD Search API

## Description

The SD Search API enables search across different datasets.

Supported configurations:

- Bigpicture image search

## Dependencies

- PostgreSQL: database for search metadata
- OpenSearch: search indexes build from the search metadata
- Snowstorm: SNOMED CT ontology server

### OpenSearch

OpenSearch indexes:

- Bigpicture: `bp-image-index.json`

## Development

### Setup

Install [uv](https://docs.astral.sh/uv/), then create the virtualenv and install all dependencies:

```bash
uv sync --dev
```

Activate the pre-commit hook to run `tox` before every commit:

```bash
uv run pre-commit install
```

### Formatting and linting

```bash
tox -e ruff
tox -e mypy
```

### Unit tests

```bash
tox -e pytest
```

### Integration tests

Integration tests require Postgres and OpenSearch to be running. Start
them with Docker Compose:

```bash
docker compose --env-file tests/integration/.env --profile dev up --build -d
```

Then run:

```bash
uv run pytest tests/integration/
```

Environmental variables are defined in `tests/integration/.env`.

The Snowstorm tests use the Snowstorm in Rahti, which has no public address. Log in to Rahti (see
[Prepare environment](#prepare-environment)) and forward a local port to it in its own terminal:

```bash
oc port-forward -n sd-search svc/snowstorm 8080
```

The server running in Docker Compose reaches the forward at `host.docker.internal`, which Docker
Desktop provides. On Linux without Docker Desktop, the name does not exist and the forward listens
only on localhost. Forward on the Docker bridge address too, instead of the command above:

```bash
oc port-forward --address 127.0.0.1,172.17.0.1 -n sd-search svc/snowstorm 8080
```

and give the server that address before starting Docker Compose:

```bash
export SNOWSTORM_DOCKER_URL=http://172.17.0.1:8080
```

To run the tests without Snowstorm, as CI does, set `SKIP_SNOWSTORM_TESTS=true`.

### Running the API and UI locally

The UI component of SD Search is available at: https://github.com/CSCfi/sd-search-ui

To run them both locally at the same time, first start the API stack, redirecting the OIDC login flow back to the UI
instead of the API itself:

```bash
OIDC_REDIRECT_URL=http://localhost:8081/search BASE_URL=http://localhost:8081 docker compose --env-file tests/integration/.env --profile dev up --build -d
```

Then, from the `sd-search-ui` repository, start the UI joined to the same Compose project so it can reach the API in the
same Docker network:

```bash
COMPOSE_PROJECT_NAME=sd-search-api docker compose up --build -d
```

The UI service will then be available at http://localhost:8081

## Deployment

Build the Docker image for deployment and push it to the image container registry used by the OpenShift's ImageStream
triggering rollout automatically.

```bash
docker build --platform=linux/amd64 -f dockerfiles/Dockerfile -t <image-registry-url>/sd-search-api:latest .

docker push <image-registry-url>/sd-search-api:latest
```

## External dependencies

### Snowstorm

[Snowstorm](https://github.com/IHTSDO/snowstorm) is a SNOMED CT terminology server used by the SD Search API
to resolve SNOMED CT terms to concepts.

#### Data import

This is only needed when importing a new SNOMED CT release into the shared instance. The full procedure is described
in https://github.com/IHTSDO/snowstorm/blob/master/docs/loading-snomed.md.

Snowstorm has no public address. Forward a local port to it in its own terminal:

```bash
oc port-forward -n sd-search svc/snowstorm 8080
```

Then check that the Snowstorm service is healthy:

```
curl http://localhost:8080/actuator/health
```

Expected output:

```
{"status":"UP","groups":["liveness","readiness"]}%       
```

#### Create import job

```
curl -i --location 'http://localhost:8080/imports' \
  --header 'Content-Type: application/json' \
  --data '{"type":"SNAPSHOT","branchPath":"MAIN","createCodeSystemVersion":true}'
```

Example output:

```
HTTP/1.1 201 
location: http://localhost:8080/imports/<ID>
```

Get the import ID (e.g. f0801e81-3740-48bd-bc3e-848c7aa7468e) from the response location header
and define the IMPORT_ID environmental variable:

```
export IMPORT_ID=<ID>
```

#### Import SNOMED release

Upload SNOMED release file (e.g. SnomedCT_InternationalRF2_PRODUCTION_20260601T120000Z.zip):

```
curl --location -X POST "http://localhost:8080/imports/${IMPORT_ID}/archive" \
  -F "file=@<SNOMED release file>"
```

The upload and import can take several hours. Poll the import status until `status` is `COMPLETED`
or until the import job is no longer available:

```
curl --location "http://localhost:8080/imports/${IMPORT_ID}"
```

Example output while running:

```
{
  "status" : "RUNNING",
  "type" : "SNAPSHOT",
  "branchPath" : "MAIN",
  "internalRelease" : false,
  "moduleIds" : [ ],
  "createCodeSystemVersion" : true
}
```

You can monitor the import progress also from the logs:

```
oc logs -f deployment/snowstorm
```

Once finished, verify that the import has been completed.

Check the imported versions:

```
curl -s http://localhost:8080/codesystems/SNOMEDCT/versions | jq '.items[] | {version, branchPath}'
```

Example output:

```
{
  "version": "2026-06-01",
  "branchPath": "MAIN/2026-06-01"
}
```

Check the MAIN branch:

```
curl -s http://localhost:8080/branches/MAIN                                     
```

Example output:

```
{
  "path" : "MAIN",
  "state" : "UP_TO_DATE",
  "containsContent" : true,
  "locked" : false,
  "creation" : "2026-06-11T05:12:34.688Z",
  "base" : "2026-06-11T05:12:34.688Z",
  "head" : "2026-06-11T05:52:38.457Z",
  "creationTimestamp" : 1781154754688,
  "baseTimestamp" : 1781154754688,
  "headTimestamp" : 1781157158457,
  ...
}
```

Get number of concepts:

```
curl -s "http://localhost:8080/MAIN/concepts?limit=1&active=true" | jq '{total}'
```

Example output:

```
{
  "total": 532824
}
```

Get a concept:

```
curl -s "http://localhost:8080/MAIN/concepts/337915000" | jq '{conceptId, active, fsn: .fsn.term}'
```

Example output:

```
{
  "conceptId": "337915000",
  "active": true,
  "fsn": "Homo sapiens (organism)"
}
```

## Using the admin CLI

The admin CLI (`search_api/scripts/admin.py`) is installed as the `admin` command. Locally, run it with
`uv run admin ...`. In the server image it is on the `PATH`, so run it as `admin ...`.

The first positional argument selects the deployment to act on. Every command under 
it acts on that deployment's own Postgres database and OpenSearch index.

The exception is `snomed`, which sits beside the deployments rather. The Snowstorm 
is a single server shared by all of the deployments.

### Prepare environment

The commands connect directly to Postgres and OpenSearch, so the environment must define
`POSTGRES_HOST`,`POSTGRES_PORT`,`POSTGRES_DB`,`POSTGRES_USER`,`POSTGRES_PASSWORD` and
`OPENSEARCH_HOST`,`OPENSEARCH_PORT`,`OPENSEARCH_USER`,and `OPENSEARCH_PASSWORD`.
`POSTGRES_USER` (default `sd_search_api`) can read and write the tables. `recreate` drops
and creates them, so it also requires `POSTGRES_ADMIN_PASSWORD` of `POSTGRES_ADMIN_USER`
(default `sd_search_admin`), who owns the tables. `OPENSEARCH_USER` (default `sd_search_api`)
has every right on the deployment's indexes and none elsewhere. The OpenSearch TLS certificate
is verified unless `OPENSEARCH_VERIFY_CERTS` is `false`; `OPENSEARCH_CA_CERTS` names the CA
certificates to verify it with. Loading 
and the ontology commands also resolve preferred terms, that require `SNOWSTORM_URL`.

Running against a deployed environment means logging in to OpenShift, taking the credentials from
Vault, and port-forwarding OpenSearch to localhost.

1. Log in to the [Rahti web console](https://rahti.csc.fi/).
2. Click your username in the top right corner.
3. Select "Copy Login Command" from the dropdown menu.
4. Authenticate again when asked.
5. Copy the resulting `oc login ... --token=...` command and paste it into your terminal.

Activate the project:

```bash
oc project sd-search
```

Take the values from
[Vault](https://vault.sdd.csc.fi:8200/ui/vault/secrets-engines/secret/kv/sd-search/details) and
export them:

```bash
export POSTGRES_HOST=
export POSTGRES_PORT=
export POSTGRES_DB=
export POSTGRES_USER=
export POSTGRES_PASSWORD=
export POSTGRES_ADMIN_USER=
export POSTGRES_ADMIN_PASSWORD=
export OPENSEARCH_PORT=
export OPENSEARCH_USER=
export OPENSEARCH_PASSWORD=
export OPENSEARCH_VERIFY_CERTS=false
export SNOWSTORM_URL="http://localhost:8080"
```

OpenSearch is reached through a port forward rather than directly, so its host is localhost.
The OpenSearch certificate does not name localhost, which is why `OPENSEARCH_VERIFY_CERTS` is
`false` above:

```bash
export OPENSEARCH_HOST=localhost
```

Start the port forward. It runs in the foreground, so leave it in its own terminal, and make sure
`OPENSEARCH_PORT` is the local side of the forward:

```bash
oc port-forward svc/opensearch 9200:9200
```

Loading and the ontology commands also need Snowstorm. Forward it in a third terminal:

```bash
oc port-forward svc/snowstorm 8080
```

Then run the CLI in another terminal:

```bash
uv run admin ...
```

As an alternative to exporting the variables, `--env-file <path>` loads them from a file. It goes
before the command group:

```bash
uv run admin --env-file <path> ...
```

`tests/integration/.env` is a working set for local integration tests.

### Bigpicture

#### Load datasets

```bash
uv run admin Bigpicture load /path/to/dataset/
```
The directory is either one dataset directory or a parent of several; which one is inferred. Only the datasets
changed since the previous `load` or `fetch` are loaded: the two commands share one resume point.

Options:
- `--full` — forget the resume point, and parse and store every dataset again, including those already stored, so
  that `--sync` re-indexes them. A dataset already stored in a newer version is skipped.
- `--dry-run` — read and validate the datasets, reporting what would be loaded, writing nothing.
- `--sync` — sync to OpenSearch after loading.
- `--show-values` — show on the console the submitted value each logged problem is about. Values may be sensitive,
  so they are never stored in `document_log`.

`.c4gh` XML files are decrypted with the Crypt4GH key set by `C4GH_KEY_FILE`, and `C4GH_PASSPHRASE` if the key is
protected.

#### Fetch from the SD Submit API

```bash
uv run admin Bigpicture fetch --sync
```

Loads published submissions from metadata-submitter instead of a directory, with the same options as `load`.
It requires sd-search-api to be registered as a sync client: see [docs/sync.md](docs/sync.md).

Either command replaces a republished dataset: images missing from the newer version are deleted from the database,
and the next sync deletes them from the OpenSearch index. An older or the same version read again deletes nothing.

#### Sync documents to OpenSearch

Send the documents pending sync to OpenSearch.

```bash
uv run admin Bigpicture sync
```

#### Clear all data

Delete every document from the database and the OpenSearch index, and 
every preferred term cache.

```bash
uv run admin Bigpicture clear
```

The deployment name has to be typed to confirm. Refused when `DEPLOYMENT_ENV=prod`.

#### Delete a dataset or an image

Delete one dataset's images from the database and the OpenSearch index, with their document logs. Use it for a
withdrawn dataset.

```bash
uv run admin Bigpicture delete-set <dataset accession>
```

Delete one image, leaving the rest of its dataset:

```bash
uv run admin Bigpicture delete <image accession>
```

The server's value counts still include the deleted documents until the next sync, or until
`POST /admin/caches/reload`.

#### Recreate the database schema and the OpenSearch index

Drop and recreate both stores, discarding all data.

```bash
uv run admin Bigpicture recreate
```

The deployment name has to be typed to confirm. Refused when `DEPLOYMENT_ENV=prod`.

#### Generate the OpenSearch index mapping

Write `search_api/api/bigpicture/index/bp-image-index.json` from the field definitions,
and commit the file.

```bash
uv run admin Bigpicture index generate
```

#### Create the OpenSearch user

Create the OpenSearch user `OPENSEARCH_USER` with the password `OPENSEARCH_PASSWORD`. The
server and the other admin commands connect to OpenSearch as this user. It has full access to
every index whose name starts with the deployment's index name, and can also check the cluster
health and send bulk requests.

Run it once for each deployment in every environment, before the server is started. It connects
as the OpenSearch admin user, `OPENSEARCH_ADMIN_USER` (default `admin`) and also needs
`OPENSEARCH_ADMIN_PASSWORD`.

```bash
uv run admin Bigpicture index user
```

#### Create the OpenSearch index

Create the index from the generated mapping. Required once per environment 
before the first sync, and fails if the index already exists.

```bash
uv run admin Bigpicture index create
```

#### Recreate the OpenSearch index

Drop the index and create it from the generated mapping, leaving the database untouched. 
Marks every document as pending sync, so follow it with `sync`.

```bash
uv run admin Bigpicture index generate 
uv run admin Bigpicture index recreate
uv run admin Bigpicture sync
```

The deployment name has to be typed to confirm. Refused when `DEPLOYMENT_ENV=prod`.

#### Refresh an ontology cache

Refresh the preferred terms this deployment caches for an ontology, updating the ontology from its
source first when the database caches it whole (e.g. SEND). SNOMED CT is served by
Snowstorm, so only its terms are refreshed.

```bash
uv run admin Bigpicture refresh snomed
uv run admin Bigpicture refresh send
```

### Snowstorm

One Snowstorm serves all deployments.

#### Import a SNOMED CT release

Import a release into Snowstorm, automating the procedure under
[Import SNOMED release](#import-snomed-release). Follow this up
with each deployment's `refresh snomed`.

```bash
uv run admin snomed import --release-file /path/to/SnomedCT_InternationalRF2_PRODUCTION_<date>.zip
uv run admin Bigpicture refresh snomed
```

## LLM search

The AI endpoint `POST /ai/filters` is configured with these environment variables:

| Variable         | Default   | Description                                                                            |
|------------------|-----------|----------------------------------------------------------------------------------------|
| `FEATURE_AI`     | `false`   | Set to `true` to enable the AI endpoint.                                               |
| `LLM_PROVIDER`   | `openai`  | The model provider, as pydantic-ai names it. `openai` is any OpenAI-compatible server. |
| `LLM_MODEL`      |           | The model name, as the provider names it.                                              |
| `LLM_BASE_URL`   |           | The server's API URL. Required for `openai`.                                           |
| `LLM_API_KEY`    |           | The server's API key. Required for `openai`.                                           |
| `LLM_MAX_TOKENS` | `1024`    | The most tokens the model may generate in one reply.                                   |
| `LLM_TIMEOUT`    | `60`      | Seconds the model may take to answer one query. After that the endpoint answers `503`. |

Providers other than `openai`, such as `anthropic`, read their credentials from their own environment variables.

The endpoint sends the model the user's query and the current filters. For sensitive data, the model
should still be self-hosted rather than a commercial provider's. Bigpicture requires a self-hosted model.

## Performance tests

See [tests/performance/README.md](tests/performance/README.md).
