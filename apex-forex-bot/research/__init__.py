"""Research simulator for the strategy modules. NOT production code.

Nothing in here is imported by the live loop, the platform API or the engine.
It exists to answer one question honestly: does a strategy beat random entries
after realistic, modelled costs. See run.py for the entry point; data is passed
in as a directory and is never stored in the repository.
"""
