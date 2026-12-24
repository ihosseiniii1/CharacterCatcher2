"""Where the panel runs: its port, public address and data folder (Railway, or any other server)."""
import ipaddress
import os
import urllib.request

DEFAULT_PORT = 8080
ON_RAILWAY = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_PROJECT_ID"))
_BASE = os.path.dirname(os.path.abspath(__file__))
# A Railway volume is used automatically: without one, every new deploy deletes the sessions and history.
DATA_DIR = os.getenv("DATA_DIR") or os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.path.join(_BASE, "data")
_IP_SERVICES = ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com")
_ip = None


def port():
    return int(os.getenv("PORT") or os.getenv("SERVER_PORT") or DEFAULT_PORT)


def public_ip():
    """The server's own public IPv4, asked from an outside service (blocking; remembered once found)."""
    global _ip
    for service in () if _ip else _IP_SERVICES:
        try:
            with urllib.request.urlopen(service, timeout=4) as reply:
                _ip = str(ipaddress.IPv4Address(reply.read(64).decode().strip()))
            break
        except (OSError, ValueError):
            continue
    return _ip


def web_url():
    """PUBLIC_HOST if set, else the Railway domain / TCP proxy, else the detected IP."""
    scheme = "https" if os.getenv("SSL_CERT") else "http"
    host = os.getenv("PUBLIC_HOST")
    if host:
        return f"{scheme}://{host}:{port()}"
    if os.getenv("RAILWAY_PUBLIC_DOMAIN"):
        return f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN')}"        # Railway forwards it to the port
    if os.getenv("RAILWAY_TCP_PROXY_DOMAIN"):
        return f"http://{os.getenv('RAILWAY_TCP_PROXY_DOMAIN')}:{os.getenv('RAILWAY_TCP_PROXY_PORT')}"
    if ON_RAILWAY:          # its IP cannot be reached from outside, so there is no address to show yet
        return None
    ip = public_ip()
    return f"{scheme}://{ip}:{port()}" if ip else None
