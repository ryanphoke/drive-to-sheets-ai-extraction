"""Google Drive access through the service account."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

log = logging.getLogger(__name__)

FOLDER_MIME = "application/vnd.google-apps.folder"
PDF_MIME = "application/pdf"
FILE_FIELDS = "id, name, mimeType, size, md5Checksum, createdTime, webViewLink, parents"


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str
    size: int | None = None
    md5: str | None = None
    created_time: str | None = None
    web_view_link: str | None = None

    @property
    def is_pdf(self) -> bool:
        return self.mime_type == PDF_MIME or (
            self.mime_type == "application/octet-stream" and self.name.lower().endswith(".pdf")
        )

    @property
    def link(self) -> str:
        return self.web_view_link or f"https://drive.google.com/file/d/{self.id}/view"


class DriveTransientError(Exception):
    """Rate limit or server error from Drive. Retry on the next poll."""


def is_transient(exc: HttpError) -> bool:
    status = getattr(exc.resp, "status", 0)
    if status in (429, 500, 502, 503, 504):
        return True
    # Drive reports per-user rate limits as 403 with these reasons.
    return status == 403 and any(r in str(exc) for r in ("rateLimitExceeded", "userRateLimitExceeded"))


class DriveClient:
    def __init__(self, credentials=None, service=None) -> None:
        self.service = service or build("drive", "v3", credentials=credentials, cache_discovery=False)

    def _call(self, request):
        try:
            return request.execute(num_retries=3)
        except HttpError as exc:
            if is_transient(exc):
                raise DriveTransientError(str(exc)) from exc
            raise

    def get_folder(self, folder_id: str) -> dict:
        return self._call(
            self.service.files().get(fileId=folder_id, fields="id, name, mimeType, driveId", supportsAllDrives=True)
        )

    def list_files(self, folder_id: str) -> list[DriveFile]:
        """Files (not folders) directly inside folder_id, oldest first."""
        query = f"'{folder_id}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'"
        files: list[DriveFile] = []
        page_token = None
        while True:
            response = self._call(
                self.service.files().list(
                    q=query,
                    fields=f"nextPageToken, files({FILE_FIELDS})",
                    orderBy="createdTime",
                    pageSize=100,
                    pageToken=page_token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
            )
            for item in response.get("files", []):
                files.append(
                    DriveFile(
                        id=item["id"],
                        name=item["name"],
                        mime_type=item["mimeType"],
                        size=int(item["size"]) if item.get("size") else None,
                        md5=item.get("md5Checksum"),
                        created_time=item.get("createdTime"),
                        web_view_link=item.get("webViewLink"),
                    )
                )
            page_token = response.get("nextPageToken")
            if not page_token:
                return files

    def download(self, file_id: str) -> bytes:
        buffer = io.BytesIO()
        request = self.service.files().get_media(fileId=file_id, supportsAllDrives=True)
        downloader = MediaIoBaseDownload(buffer, request, chunksize=8 * 1024 * 1024)
        try:
            done = False
            while not done:
                _, done = downloader.next_chunk(num_retries=3)
        except HttpError as exc:
            if is_transient(exc):
                raise DriveTransientError(str(exc)) from exc
            raise
        return buffer.getvalue()

    def move(self, file_id: str, to_folder_id: str) -> None:
        """Move a file into to_folder_id, removing it from every current parent."""
        current = self._call(self.service.files().get(fileId=file_id, fields="parents", supportsAllDrives=True))
        parents = [p for p in current.get("parents", []) if p != to_folder_id]
        self._call(
            self.service.files().update(
                fileId=file_id,
                addParents=to_folder_id,
                removeParents=",".join(parents),
                fields="id, parents",
                supportsAllDrives=True,
            )
        )

    def find_or_create_folder(self, name: str, parent_id: str) -> str:
        """The ID of the subfolder `name` inside parent_id, creating it if missing."""
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        query = f"'{parent_id}' in parents and name = '{escaped}' and mimeType = '{FOLDER_MIME}' and trashed = false"
        response = self._call(
            self.service.files().list(
                q=query, fields="files(id, name)", supportsAllDrives=True, includeItemsFromAllDrives=True
            )
        )
        if response.get("files"):
            return response["files"][0]["id"]
        log.info("Creating folder %r inside the inbox folder", name)
        created = self._call(
            self.service.files().create(
                body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
                fields="id",
                supportsAllDrives=True,
            )
        )
        return created["id"]
