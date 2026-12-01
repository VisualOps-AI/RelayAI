import sys

import uvicorn
from pydantic import ValidationError

from relayai.config import Settings
from relayai.logs import configure_logging
from relayai.main import create_app


def main() -> None:
    try:
        settings = Settings()
    except ValidationError as error:
        sys.exit(f"RelayAI could not start. Check your .env file.\n{error}")

    configure_logging(settings.secret_values())
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        # Trusting X-Forwarded-For would let callers evade per-address limits.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
