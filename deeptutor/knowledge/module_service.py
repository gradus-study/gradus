# Modified by the Gradus project, 2026.
"""Background services contributed by this installed module."""


async def start_github_sync(application_container) -> None:
    from deeptutor.services.github_source.sync_service import get_sync_service

    await get_sync_service().start()


async def stop_github_sync(application_container) -> None:
    from deeptutor.services.github_source.sync_service import get_sync_service

    await get_sync_service().stop()


async def start_attachment_cleanup(application_container) -> None:
    from deeptutor.services.rag.attachment_cleanup import start_attachment_cleanup as start

    await start(application_container)


async def stop_attachment_cleanup(application_container) -> None:
    from deeptutor.services.rag.attachment_cleanup import stop_attachment_cleanup as stop

    await stop(application_container)
