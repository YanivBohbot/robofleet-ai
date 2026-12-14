"""RoboFleet AI fleet agent: a read-only Strands agent on Amazon Bedrock (ADR-0017).

Role in the architecture: the Python AI service of the platform (ADR-0003). It answers questions
about the simulated fleet over HTTP, with the caller's own backend token, and never controls a
robot (CLAUDE.md constraint 3). Start reading at ARCHITECTURE.md, then `main.py`.
"""

__version__ = "0.1.0"
