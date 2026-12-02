"""
Guider-We: camera-guided Gigi for blind and visually impaired travellers.

Run ``gigi guide`` (or ``python -m gigi.guider``) and open http://<robot-ip>:8080.
See docs/GUIDER.md for wiring, setup and the vision-model training guide.
"""

__all__ = ["GuiderConfig", "GuiderRobot"]


def __getattr__(name):  # lazy imports keep `import gigi.guider` cheap
    if name == "GuiderConfig":
        from gigi.guider.config import GuiderConfig

        return GuiderConfig
    if name == "GuiderRobot":
        from gigi.guider.runtime import GuiderRobot

        return GuiderRobot
    raise AttributeError(name)
