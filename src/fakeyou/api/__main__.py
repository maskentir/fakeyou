import uvicorn

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.web import WEB_BUILD
from fakeyou.config.settings import Settings


def main() -> None:
    settings = Settings()
    uvicorn.run(
        create_app(settings, ApiDeps(web_build=WEB_BUILD)),
        host=settings.api.host,
        port=settings.api.port,
        proxy_headers=True,
        forwarded_allow_ips=settings.api.forwarded_allow_ips,
        log_level="info",
    )


if __name__ == "__main__":
    main()
