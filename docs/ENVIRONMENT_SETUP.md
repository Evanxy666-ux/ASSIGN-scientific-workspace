# Environment setup and isolation

Historically tested Windows CPU profile: platform Python 3.14.4, separate Python 3.11 chemistry environment with RDKit, PostgreSQL 18.6, Node and npm with the supplied lock. The CPU platform does not require a GPU, SSH account or model key. Use a new database, storage root and loopback ports per installation. See the capability matrix for which results were actually tested. Do not install services, enable a scheduler, use cloud credentials or reuse production storage as part of inspecting this freeze.

Optional environments are separate: PLIP with Open Babel for contact analysis; ADMET-AI with matched endpoint metadata, model assets and runtime; a validated MSA parser and a permitted service or local method for new MSA generation. Operators obtain the dependencies and their licenses directly. No live external requests are part of source verification.
