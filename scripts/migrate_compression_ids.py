"""Run the one-time persistence migrations."""

from lakegen.core.persistence import persistence
from lakegen.core.persistence.migrations import migrate


def main() -> None:
    try:
        with persistence.transaction() as connection:
            migrate(connection)
    finally:
        persistence.close()


if __name__ == "__main__":
    main()
