"""Use cases behind tycoon's commands.

A service takes explicit config, reads through the adapters' protocols and
returns a typed result. It never prints, exits, or imports typer or rich; the
command that calls it decides how to show the result.
"""
