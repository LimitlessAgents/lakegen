"""Apply database migrations and exit.

Run before the API starts, for example in a container entrypoint, in
``make dev``, or with ``uv run python -m lakegen.migrate``.
"""

from lakegen.core.persistence import persistence


def main() -> None:
    try:
        persistence.ensure_schema()
    finally:
        persistence.close()


if __name__ == "__main__":
    main()
