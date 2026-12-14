import os
import time
from typing import Dict

import jwt
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError, PyJWKError
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import requests

# --- OIDC Configuration ---
OIDC_AUTHORITY = os.getenv(
    "OIDC_AUTHORITY", "https://dev.loginproxy.gov.bc.ca/auth/realms/standard"
)
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "burn-severity-6058")

# --- Caching for OIDC provider's public keys ---
jwks_cache = None
jwks_cache_time = 0
CACHE_TTL_SECONDS = 3600  # Cache for 1 hour

http_bearer = HTTPBearer()


def get_jwks() -> Dict:
    """
    Fetches and caches the JSON Web Key Set (JWKS) from the OIDC provider.
    The JWKS contains the public keys used to verify JWT signatures.
    """
    global jwks_cache, jwks_cache_time
    now = time.time()

    if jwks_cache and (now - jwks_cache_time < CACHE_TTL_SECONDS):
        return jwks_cache

    try:
        oidc_config_url = f"{OIDC_AUTHORITY}/.well-known/openid-configuration"
        oidc_config_response = requests.get(oidc_config_url, timeout=5)
        oidc_config_response.raise_for_status()
        oidc_config = oidc_config_response.json()

        jwks_uri = oidc_config.get("jwks_uri")
        if not jwks_uri:
            raise HTTPException(
                status_code=500, detail="jwks_uri not found in OIDC config"
            )

        jwks_response = requests.get(jwks_uri, timeout=5)
        jwks_response.raise_for_status()

        jwks_cache = jwks_response.json()
        jwks_cache_time = now
        return jwks_cache
    except requests.exceptions.RequestException as e:
        raise HTTPException(
            status_code=503, detail=f"Could not fetch OIDC public keys: {e}"
        )


async def verify_token(
    token: HTTPAuthorizationCredentials = Depends(http_bearer),
) -> Dict:
    """
    FastAPI dependency to extract, validate, and decode an OIDC JWT.
    """
    if token is None:
        raise HTTPException(
            status_code=401,
            detail="Bearer token not provided",
            headers={"WWW-Authenticate": "Bearer"},
        )

    jwt_string = token.credentials

    try:
        unverified_header = jwt.get_unverified_header(jwt_string)
    except InvalidTokenError as e:
        raise HTTPException(
            status_code=401,
            detail=f"Could not parse token header: {e}",
            headers={"WWW-Authenticate": "Bearer"},
        )

    kid = unverified_header.get("kid")
    jwks = get_jwks()

    matching_jwk = next(
        (key for key in jwks.get("keys", []) if kid and key.get("kid") == kid),
        None,
    )
    if not matching_jwk:
        raise HTTPException(
            status_code=401,
            detail="Public key for token signature not found in JWKS",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        public_key = jwt.PyJWK.from_dict(matching_jwk).key
        payload = jwt.decode(
            jwt_string,
            public_key,
            algorithms=["RS256"],
            issuer=OIDC_AUTHORITY,
            audience=OIDC_CLIENT_ID,
        )
        return payload
    except ExpiredSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except (InvalidTokenError, PyJWKError) as e:
        raise HTTPException(
            status_code=401,
            detail=f"Token validation failed: {e}",
            headers={"WWW-Authenticate": "Bearer"},
        )