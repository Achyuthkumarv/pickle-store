import pytest


@pytest.fixture(autouse=True)
def _temporary_media_root(settings, tmp_path):
    """Uploaded and generated images go to a temporary folder, never the project's media/."""
    settings.MEDIA_ROOT = tmp_path / "media"
