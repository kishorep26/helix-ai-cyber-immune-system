"""ASGI entrypoint for platforms that import a module-level `app` (e.g. Vercel's Python runtime).

Configuration comes from the environment (see .env.example and docs/deploy.md).
"""

from helix.api.main import create_app

app = create_app()
