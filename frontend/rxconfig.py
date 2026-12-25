import reflex as rx
from reflex.plugins.sitemap import SitemapPlugin

config = rx.Config(
    app_name="rag_studio",
    env_file=".env",
    frontend_port=3000,
    backend_port=8001,
    plugins=[
        rx.plugins.RadixThemesPlugin(
            theme=rx.theme(
                appearance="light",
                has_background=True,
                accent_color="orange",
                gray_color="sand",
                radius="large",
                scaling="100%",
            )
        ),
    ],
    disable_plugins=[SitemapPlugin],
)
