"""jobmine: turn cluster job history into reusable flow knowledge.

A generic engine plus a site profile. The engine implements the universal
process (deconstruct commands, follow include chains, aggregate parameter
domains, locate failure hotspots); the profile holds everything a company
must customise, so the same code runs unchanged at a different site.
"""

__version__ = '0.1.0'
