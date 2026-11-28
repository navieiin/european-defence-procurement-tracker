import os

try:
    import tomllib                      # Python 3.11+
except ModuleNotFoundError:             # older Python: pip install tomli
    import tomli as tomllib

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config():
    path = os.path.join(PROJECT_ROOT, "config", "pipeline.toml")
    with open(path, "rb") as f:
        return tomllib.load(f)


def project_path(relative):
    return os.path.join(PROJECT_ROOT, relative)
