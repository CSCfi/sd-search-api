"""Fetching published submissions from the Bigpicture submit API."""

import io
import logging
import zipfile
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from functools import partial
from typing import override

from fsspec.implementations.zip import ZipFileSystem  # type: ignore

from search_api.api.bigpicture.extract.document import extract_dataset_documents
from search_api.api.bigpicture.models import BP_DATASET_ID_FIELD
from search_api.api.opensearch.models import ExtractedDocument
from search_api.conf import sd_submit_sync_config
from search_api.exceptions import UserException
from search_api.services.fetch import (
    DocumentSet,
    DocumentSource,
    SdSubmitFetchClient,
    document_set_id,
)
from search_api.utils.token import sign_service_token

logger = logging.getLogger(__name__)


def _extract_archive(archive: bytes) -> Iterator[ExtractedDocument]:
    """
    Read the documents of one submission archive fetched from the Bigpicture submit API.

    The Bigpicture submit API returns a submission as a zip archive of
    the submitted and accessioned XML documents, using the file and
    directory names from the Bigpicture submission preparation guide.

    :param archive: The zip archive of one submission.
    :raises UserException: if the archive is not a readable zip archive.
    :return: The extracted documents.
    """

    try:
        fs = ZipFileSystem(io.BytesIO(archive))
    except zipfile.BadZipFile as ex:
        raise UserException(
            "The submission archive is not a readable zip archive."
        ) from ex

    # The SD Submit API assigns dataset and image accessions.
    return extract_dataset_documents("/", fs, require_image_accessions=True)


# Publish date in SD Submit is set when publishing starts but saved in the database
# only when the publish is completed. Fetching before the marker is needed to make
# sure that fetch does not miss any submissions.
_FETCH_OVERLAP = timedelta(minutes=10)


class BigpictureRemoteSource(DocumentSource):
    """Fetches the submissions published by the Bigpicture submit API."""

    @override
    async def read(
        self,
        root: str | None = None,
        marker: str | None = None,
    ) -> AsyncIterator[DocumentSet]:
        """
        Fetch the submissions published since the marker, oldest published first.

        :param root: Ignored parameter.
        :param marker: The publication date a previous fetch reached, in ISO 8601, or None
            for every published submission.
        :return: The dataset from each published submission.
        """

        marker_date = datetime.fromisoformat(marker) if marker else None
        published_since = marker_date - _FETCH_OVERLAP if marker_date else None

        config = sd_submit_sync_config()
        token = partial(
            sign_service_token,
            private_key=config.SD_SUBMIT_PRIVATE_KEY.get_secret_value(),
            issuer=config.SD_SUBMIT_ISSUER,
            audience=config.SD_SUBMIT_AUDIENCE,
        )
        async with SdSubmitFetchClient(config.SD_SUBMIT_API_URL, token) as client:
            submissions = await client.get_published_submissions(published_since)
            logger.info(
                "%d submission(s) published %s.",
                len(submissions),
                f"since {published_since.isoformat()}"
                if published_since
                else "in total",
            )

            for submission in submissions:
                archive = await client.get_submission_objects(submission.submission_id)

                try:
                    documents = list(_extract_archive(archive))
                except Exception:
                    logger.exception(
                        "Failed to extract documents from submission %r.",
                        submission.submission_id,
                    )
                    raise

                logger.info(
                    "Fetched submission %r with %d document(s).",
                    submission.submission_id,
                    len(documents),
                )

                # A submission in the overlap was published before the marker.
                # Its marker is the given one, so that storing it does not move
                # the marker back.
                published = submission.published
                if marker_date is not None and published < marker_date:
                    published = marker_date

                # A submission is one dataset.
                yield DocumentSet(
                    id=document_set_id(documents, BP_DATASET_ID_FIELD),
                    marker=published.isoformat(),
                    modified_at=submission.published,
                    documents=documents,
                )
