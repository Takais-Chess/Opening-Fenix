import sys
import threading
from typing import Any, Dict

_SSL_CONTEXT_LOCK = threading.Lock()
_SSL_CONTEXT_CACHE: Dict[bool, Any] = {}

def get_ssl_context(verify: bool = True):
    """
    Creates (and caches per verify flag) a robust SSLContext for HTTPS requests.
    - If verify=False, returns an unverified context.
    - If verify=True, loads certifi CA bundle and merges all Windows Root and CA store certificates.
    """
    verify_key = bool(verify)
    cached = _SSL_CONTEXT_CACHE.get(verify_key)
    if cached is not None:
        return cached

    with _SSL_CONTEXT_LOCK:
        cached = _SSL_CONTEXT_CACHE.get(verify_key)
        if cached is not None:
            return cached

        import ssl
        if not verify_key and hasattr(ssl, "_create_unverified_context"):
            ctx = ssl._create_unverified_context()
            try:
                ctx.set_alpn_protocols(['http/1.1'])
            except Exception:
                pass
            if hasattr(ctx, 'post_handshake_auth') and ctx.post_handshake_auth is not None:
                ctx.post_handshake_auth = True
            _SSL_CONTEXT_CACHE[verify_key] = ctx
            return ctx

        try:
            try:
                import certifi
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                ctx = ssl.create_default_context()

            if sys.platform == "win32" and hasattr(ssl, "enum_certificates"):
                for store_name in ("ROOT", "CA"):
                    try:
                        for cert, encoding, trust in ssl.enum_certificates(store_name):
                            if encoding == "x509_asn":
                                ctx.load_verify_locations(cadata=cert)
                    except Exception:
                        pass
            try:
                ctx.set_alpn_protocols(['http/1.1'])
            except Exception:
                pass
            if hasattr(ctx, 'post_handshake_auth') and ctx.post_handshake_auth is not None:
                ctx.post_handshake_auth = True
            _SSL_CONTEXT_CACHE[verify_key] = ctx
            return ctx
        except Exception:
            ctx = ssl.create_default_context()
            _SSL_CONTEXT_CACHE[verify_key] = ctx
            return ctx


def safe_urlopen(req, timeout: int = 15, allow_unverified_fallback: bool = False):
    """
    Executes urllib.request.urlopen with verified TLS (certifi + Windows certificate store).
    Does NOT silently downgrade to unverified TLS on certificate errors unless
    allow_unverified_fallback=True is explicitly requested.
    """
    import ssl
    import urllib.request
    import urllib.error

    ctx = get_ssl_context(verify=True)
    try:
        return urllib.request.urlopen(req, context=ctx, timeout=timeout)
    except (urllib.error.URLError, ssl.SSLError, Exception) as e:
        err_str = str(e)
        if "CERTIFICATE_VERIFY_FAILED" in err_str or "certificate verify failed" in err_str or "SSLCertVerificationError" in err_str:
            if allow_unverified_fallback:
                unverified_ctx = get_ssl_context(verify=False)
                return urllib.request.urlopen(req, context=unverified_ctx, timeout=timeout)
        raise

