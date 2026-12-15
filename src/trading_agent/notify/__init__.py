"""Iter 7's notifications (iter7-notifications sad §5): what changed since the last delivery, the
catalogue of messages, when each process is next due, and sending and reporting through
:mod:`trading_agent.fetch` — outbound only, to one chat and one watcher (ADR 0021).

Pure where it can be, tested on models alone, as :mod:`trading_agent.candidates` is: the processes
decide only when to notify; this package decides what to say.
"""
