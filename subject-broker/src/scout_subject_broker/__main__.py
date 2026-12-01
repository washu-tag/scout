import uvicorn

from .config import settings


def main() -> None:
    uvicorn.run(
        "scout_subject_broker.app:app",
        host="0.0.0.0",
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
