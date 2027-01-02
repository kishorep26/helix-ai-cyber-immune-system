"""What the platform imports. Wrong settings stop it here, before the first visitor."""

from helix.api.main import create_app
from helix.settings import Settings

app = create_app(Settings.from_env())
