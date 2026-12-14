"""rolepulse — multi-track job aggregator with durable duplicate suppression.

Layering (each layer only imports from the ones above it):

    domain/     pure rules: tracks, filters, scoring, fingerprints. No I/O.
    models      the Job record that flows through every stage.
    sources/    inbound adapters, one per job board. Return Jobs.
    storage/    SQLite persistence and the duplicate index.
    exporters/  outbound adapters: HTML, CSV, worklist.
    notifiers/  outbound adapters: Telegram.
    pipeline    orchestration — the only module that knows the order.
    cli         argument parsing and terminal output.
"""

__version__ = "3.0.0"
