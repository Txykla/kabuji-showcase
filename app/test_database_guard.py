"""In-process capability for the isolated scratch PostgreSQL test launcher.

Not an OS-level firewall. Normal application startup never enables this target.
"""
_owned_url = None

def authorize_owned_target(url):
    global _owned_url
    if _owned_url is not None:
        raise RuntimeError('A scratch target is already configured')
    _owned_url = url

def is_owned_target(url):
    return _owned_url is not None and url == _owned_url
