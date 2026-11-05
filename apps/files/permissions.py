"""Who can read and edit a file.

Owner-only for now. Sharing (ad-hoc shares and shared folders) extends these
two functions, and everything else goes through them: the web UI, the API,
and the MCP tools.
"""


def can_read(user, file) -> bool:
    return user.is_authenticated and file.owner_id == user.pk


def can_edit(user, file) -> bool:
    return user.is_authenticated and file.owner_id == user.pk
