import logging

import uvicorn
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from search_api.api.admin.routes import router as admin_router
from search_api.api.auth.routes import router as auth_router
from search_api.api.beacon.routes import make_beacon_router
from search_api.api.deployments import get_domain
from search_api.api.domain import make_lifespan
from search_api.api.exception_handlers import register_exception_handlers
from search_api.api.jwk.routes import make_jwk_router
from search_api.api.middlewares import AuditMiddleware, AuthMiddleware
from search_api.conf import admin_config, deployment_config, oidc_config
from search_api.services.access_token import AccessTokenValidator
from search_api.services.auth import AuthServiceHandler
from search_api.services.oidc_metadata import ProviderMetadata
from search_api.utils.log import configure_logging

# uvicorn search_api.main:app --reload

# Logging is configured here, once, for the whole server.
_log_level = deployment_config().LOG_LEVEL
configure_logging(_log_level, deployment_config().LOG_FORMAT)
# httpx logs the URL of each request at INFO. A URL can hold words from a
# user's query, such as the term of a Snowstorm search, so it is logged only
# at DEBUG.
if _log_level == "INFO":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # pydantic-ai

_domain = get_domain(deployment_config().DEPLOYMENT_TYPE)

# Required OIDC settings validated here so a misconfigured deployment fails at
# startup instead of only on the first /login or first request carrying a token.
oidc_config()

app = FastAPI(
    title=_domain.beacon_name,
    version="1.0",
    lifespan=make_lifespan(_domain),
)

# One validator, and its discovery document, for the login flow and the middleware: the
# token a login has just checked is then already in the validator's key cache. The
# login itself (idpyoidc's RPHandler) fetches the discovery document separately.
_provider_metadata = ProviderMetadata()
_validator = AccessTokenValidator(_provider_metadata)
app.state.auth_service = AuthServiceHandler(_provider_metadata, _validator)
app.add_middleware(
    AuthMiddleware, validator=_validator, auth_service=app.state.auth_service
)
# Add the audit middleware last so that it wraps the authentication middleware.
# The audit record is written once the request is done, so the record has the
# user the authentication middleware set. The record also has the status of
# every response, including a refused request's.
app.add_middleware(AuditMiddleware)

app.include_router(make_beacon_router(_domain))
app.include_router(auth_router)
app.include_router(make_jwk_router(_domain.public_jwks))
register_exception_handlers(app)

if admin_config().ADMIN_KEY:
    app.include_router(admin_router)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


def main():
    # log_config=None stops uvicorn from setting up its own logging. Its lines then
    # go through the root logger, in LOG_FORMAT. access_log=False turns off its
    # request log, which records the client address. The audit log records every
    # request instead.
    uvicorn.run(app, host="0.0.0.0", port=8000, log_config=None, access_log=False)
