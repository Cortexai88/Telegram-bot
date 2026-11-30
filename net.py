"""HTTPS helper: exe ke andar certifi ke certificates use karo, taake naye Windows Server par
'CERTIFICATE_VERIFY_FAILED' na aaye (wahan Windows certificate store aksar adhoora hota hai)."""
import ssl
import urllib.request

try:
    import certifi
    _CA = certifi.where()
except Exception:
    _CA = None


def ssl_context():
    ctx = ssl.create_default_context(cafile=_CA) if _CA else ssl.create_default_context()
    if _CA:
        try:
            ctx.load_default_certs()      # Windows store bhi saath mein
        except Exception:
            pass
    return ctx


def urlopen(req, timeout=20):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())
