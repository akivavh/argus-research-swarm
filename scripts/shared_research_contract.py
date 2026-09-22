"""Checkout alias for the installed contract module.

The wheel and the editable install load ``research_swarm.shared_research_contract``.
This module remains so checkout scripts and tests can keep the historical
import. It is not force-included into the wheel: a top-level ``scripts``
package in site-packages would shadow the checkout. Refs #168.
"""

from research_swarm.shared_research_contract import *  # noqa: F401,F403
