"""Experiment agents and the optional cancellation contract a worker may use on them.

`dissclaimer.agents.openhands` holds the OpenHands agent. Importing this
package imports nothing from OpenHands.
"""

from dissclaimer.agents._cancellation import CancellableAgent

__all__ = ["CancellableAgent"]
