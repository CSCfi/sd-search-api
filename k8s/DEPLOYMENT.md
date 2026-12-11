# Deploying to a new Rahti project

This guide sets up the whole SD Search deployment in an empty Rahti (OpenShift) project from the manifests in this
directory. Every manifest uses placeholder values; replace them before applying. The examples assume the project is
called `sd-search`, which every manifest names as its `namespace`. For another name, change `namespace:` in each
file or remove it and rely on `oc project`.

## What gets deployed

| Directory         | Objects                                                  | Purpose                                                       |
|-------------------|----------------------------------------------------------|---------------------------------------------------------------|
| `network-policy/` | 2 NetworkPolicies                                        | Only the router and pods in the project can reach the pods.   |
| `opensearch/`     | ImageStream, Secret, Service, StatefulSet                | Search index. TLS and the security plugin are on.             |
| `elasticsearch/`  | PVC, Service, StatefulSet                                | Snowstorm's store. **No security**, so it must stay internal. |
| `snowstorm/`      | PVC, Service, Deployment                                 | SNOMED CT terminology server the API resolves concepts with.  |
| `sd-search-api/`  | ImageStream, ConfigMap, Secret, Service, Deployment      | The API. Internal only: the UI's nginx proxies to it.         |
| `sd-search-ui/`   | ImageStream, Service, Deployment, Issuer, Certificate, Ingress | The UI and its public HTTPS host name.                  |

```
internet ──> router ──> Ingress (TLS) ──> sd-search-ui ──> sd-search-api ──┬──> opensearch
                                                                           ├──> snowstorm ──> elasticsearch
                                                                           └──> PostgreSQL (outside Rahti)
```

PostgreSQL is not part of the project: the API uses an external instance.

## Prerequisites

- `oc`, `docker` and `uv` installed, and this repository checked out.
- A Rahti project, and `oc login` done (Rahti web console → your user name → *Copy login command*).
- A PostgreSQL database reachable from Rahti, and a superuser or owner account on it.
- A public host name for the UI whose DNS **CNAME points to `router.2.rahtiapp.fi`**. Let's Encrypt validates the
  certificate over HTTP, so this has to resolve before step 7.
- An OIDC client registered with LS AAI, with redirect URI `https://<HOSTNAME>/callback` and refresh tokens
  (`offline_access`) allowed.
- The UI image, built from the UI repository.
- Optionally: a SNOMED CT release file (`SnomedCT_*.zip`), the metadata-submitter sync registration
  ([docs/sync.md](../docs/sync.md)), and an LLM endpoint if `FEATURE_AI` is to be enabled.

Store every password and key you generate below in the team's secret store. None belongs in this repository.

## 1. Select the project

```bash
oc project sd-search
```

## 2. Network policies

```bash
oc apply -f k8s/network-policy/
```

`deny-other-namespaces-access` admits traffic only from pods in the project, and `allow-from-router` lets the
OpenShift router reach the UI. Apply both: without the second one, the public host name answers with errors.

## 3. Image streams and images

```bash
oc apply -f k8s/opensearch/imagestream.yaml -f k8s/sd-search-api/imagestream.yaml -f k8s/sd-search-ui/imagestream.yaml
```

Images are pushed to the project's internal registry by hand. Log in once:

```bash
REGISTRY=image-registry.apps.2.rahti.csc.fi
oc whoami -t | docker login -u unused --password-stdin $REGISTRY
```

Then push the three images:

```bash
# API, from this repository
docker build --platform=linux/amd64 -f dockerfiles/Dockerfile -t $REGISTRY/sd-search/sd-search-api:latest .
docker push $REGISTRY/sd-search/sd-search-api:latest

# OpenSearch, mirrored from Docker Hub
docker pull --platform=linux/amd64 opensearchproject/opensearch:2
docker tag opensearchproject/opensearch:2 $REGISTRY/sd-search/opensearch:2
docker push $REGISTRY/sd-search/opensearch:2

# UI, built in the UI repository
docker tag <ui-image> $REGISTRY/sd-search/sd-search-ui:latest
docker push $REGISTRY/sd-search/sd-search-ui:latest
```

In the `opensearch`, `sd-search-api` and `sd-search-ui` workload manifests, replace
`your-registry.example.com/sd-search/...` with the in-cluster address of the same image,
`image-registry.openshift-image-registry.svc:5000/sd-search/<image>:<tag>`.

Snowstorm, Elasticsearch and busybox are pulled from their public registries and need no image stream.

## 4. OpenSearch

In `opensearch/secret.yaml`, set `OPENSEARCH_PASSWORD`. It becomes the password of OpenSearch's built-in `admin`
user, so it must satisfy OpenSearch's strength rules (long, with upper and lower case, a digit and a symbol), or the
pod will not start. Then:

```bash
oc apply -f k8s/opensearch/
oc rollout status statefulset/opensearch
```

The StatefulSet claims a 20 Gi volume. Set `storageClassName` in the manifest if the default class will not do.

## 5. Elasticsearch and Snowstorm

```bash
oc apply -f k8s/elasticsearch/
oc rollout status statefulset/elasticsearch
oc apply -f k8s/snowstorm/
oc rollout status deployment/snowstorm
```

Elasticsearch claims 50 Gi and requests 8 Gi of memory; Snowstorm requests 4 Gi. Check that the project quota
allows this (`oc describe quota`). Snowstorm waits for Elasticsearch in an init container, then takes a minute or two
to answer.

Snowstorm starts empty. Import a SNOMED CT release, through a port forward, before loading any data: a load resolves
SNOMED codes against it. The import takes hours.

```bash
oc port-forward svc/snowstorm 8080:8080     # in its own terminal
SNOWSTORM_URL=http://localhost:8080 uv run python scripts/admin.py snomed import --release-file <SnomedCT_*.zip>
```

## 6. PostgreSQL

The schema has two roles, both with the default names in `search_api/conf.py`: `sd_search_admin`, who owns the
tables, and `sd_search_api`, who reads and writes them. As the database superuser or owner:

```sql
CREATE ROLE sd_search_admin LOGIN PASSWORD '<admin password>';
CREATE ROLE sd_search_api   LOGIN PASSWORD '<api password>';
GRANT USAGE, CREATE ON SCHEMA public TO sd_search_admin;
```

Then create the tables as the admin user:

```bash
psql -h <POSTGRES_HOST> -p <POSTGRES_PORT> -U sd_search_admin -d <POSTGRES_DB> -v api_user=sd_search_api \
  -f search_api/database/schema/create.sql -f search_api/database/schema/grant.sql
```

This is what `dockerfiles/postgres-init.sh` does for the local docker compose database.

## 7. TLS certificate and public host name

In `sd-search-ui/issuer.yaml` replace `<EMAIL>` with the address Let's Encrypt should send expiry notices to. In
`certificate.yaml` and `ingress.yaml` replace `sd-search-ui.apps.example.com` (twice in each) with the UI's host
name. Then:

```bash
oc apply -f k8s/sd-search-ui/issuer.yaml
oc apply -f k8s/sd-search-ui/certificate.yaml
oc get certificate nginx -w                  # wait until READY is True
```

cert-manager stores the certificate in the `custom-tls-certs` secret and renews it 15 days before it expires. If
`READY` stays `False`, `oc describe certificate nginx` and `oc get challenges` show why; usually the DNS record does not
resolve to the Rahti router yet. The ingress (applied in step 9) serves the certificate, and OpenShift creates a Route
from it.

This follows CSC's guide to custom domain names in Rahti, using its cert-manager method.

## 8. The API

Fill in `sd-search-api/configmap.yaml`:

| Key                 | Value                                                                 |
|---------------------|-----------------------------------------------------------------------|
| `DEPLOYMENT_TYPE`   | `Bigpicture`                                                          |
| `DEPLOYMENT_ENV`    | `prod`, `staging`, `test` or `dev`. `prod` refuses the destructive admin commands. |
| `OPENSEARCH_HOST`   | `opensearch`                                                          |
| `OPENSEARCH_USER`   | `sd_search_api`                                                       |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB` | The external database.                    |
| `SNOWSTORM_URL`     | `http://snowstorm:8080`                                               |
| `BASE_URL`          | `https://<HOSTNAME>`: the UI's host name, not an API one.             |
| `OIDC_URL`          | The LS AAI issuer URL.                                                |
| `OIDC_REDIRECT_URL` | Where to send the user after login and logout, e.g. the UI's search page. |

and `sd-search-api/secret.yaml`:

| Key                   | Value                                                                        |
|-----------------------|------------------------------------------------------------------------------|
| `POSTGRES_PASSWORD`   | `sd_search_api`'s password from step 6.                                      |
| `OPENSEARCH_PASSWORD` | A new password for the `sd_search_api` OpenSearch user, created below. Not the admin one. |
| `ADMIN_KEY`           | A random string. It enables `/admin`; leave it empty to keep `/admin` unmounted. |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | The LS AAI client.                                          |
| `LLM_API_KEY`         | Only with `FEATURE_AI: "true"`, which also needs `LLM_MODEL` and `LLM_BASE_URL` (see the main README). |

To have the server publish its signing key at `GET /jwk` for metadata-submitter, also add `SD_SUBMIT_API_URL`,
`SD_SUBMIT_AUDIENCE` and `SD_SUBMIT_PRIVATE_KEY` as described in [docs/sync.md](../docs/sync.md).

The server needs its OpenSearch user and index before it starts. Create them through a port forward, from a shell
with the settings above exported (see *Using admin.py* in the main README; the host is `localhost` there, and
`OPENSEARCH_VERIFY_CERTS=false` since OpenSearch's certificate does not name it):

```bash
oc port-forward svc/opensearch 9200:9200     # in its own terminal
OPENSEARCH_ADMIN_PASSWORD=<OpenSearch admin password from step 4> \
  uv run python scripts/admin.py Bigpicture index user
uv run python scripts/admin.py Bigpicture index create
```

Then deploy the API:

```bash
oc apply -f k8s/sd-search-api/
oc rollout status deployment/sd-search-api
```

The readiness probe calls `/health`, which answers only once both Postgres and OpenSearch do. If the pod never gets
ready, `oc logs deployment/sd-search-api` names the store it could not reach.

## 9. The UI

In `sd-search-ui/deployment.yaml`, set `DOD_URL` to the Dataset-on-Demand submission endpoint. `BACKEND_URL` already
points at the API's service. Then:

```bash
oc apply -f k8s/sd-search-ui/service.yaml -f k8s/sd-search-ui/deployment.yaml -f k8s/sd-search-ui/ingress.yaml
oc rollout status deployment/sd-search-ui
```

`https://<HOSTNAME>` should now serve the UI with a valid certificate, and logging in should return to it.

## 10. Load data

Through the port forwards of step 8, with the same environment:

```bash
uv run python scripts/admin.py Bigpicture fetch --sync         # from metadata-submitter (docs/sync.md)
uv run python scripts/admin.py Bigpicture load <dir> --sync    # or from a directory
```

The server notices the sync within `VALUE_COUNT_CACHE_REFRESH` (5 minutes by default) and refreshes its value counts.

## Checking the deployment

```bash
oc get pods                                  # all Running and ready
oc get certificate nginx                     # READY True
curl -s https://<HOSTNAME>/api/health        # through the UI's nginx, if it proxies /api/
```

`GET /status` (behind login) shows how many documents are indexed and pending, and when the last sync ran.

## Updating

- **API or UI:** push a new image with the same tag, then `oc rollout restart deployment/<name>`. The deployments
  have no image trigger, so a push alone does not roll them out.
- **OpenSearch mapping changes:** see *Recreate the OpenSearch index* in the main README.
- **New SNOMED CT release:** `snomed import`, then `Bigpicture refresh snomed`.
