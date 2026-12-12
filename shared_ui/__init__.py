"""Shared darkroom UI assets for NegativeCutter and NegativeCutter Dust."""


def install_theme(app, window, *, settings=None):
    """Install once after constructing the main window, before show()."""
    from .appearance import Appearance

    if not hasattr(window, "_nc_appearance"):
        window._nc_appearance = Appearance(app, window, settings)
    return window._nc_appearance
