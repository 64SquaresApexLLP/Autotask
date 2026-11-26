"""
Platform policy configuration package.

If `src` is placed ahead of project root on sys.path and bare `import config`
resolves here instead of `<root>/config.py`, transparently load and expose
`<root>/config.py` attributes so legacy `from config import SF_DATABASE` keeps working.
"""

import importlib.util
import os
import sys

if __name__ == "config":
    _root_cfg = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "config.py",
    )
    if os.path.exists(_root_cfg):
        _spec = importlib.util.spec_from_file_location("_root_config", _root_cfg)
        if _spec and _spec.loader:
            _mod = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__")})
