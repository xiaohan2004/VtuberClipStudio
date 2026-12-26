"""Custom application exception hierarchy."""

from __future__ import annotations


class AppError(Exception):
    """Base error with a user-friendly Chinese message."""


class TaskCancelledError(AppError):
    """Raised when a user cancels a background task."""


class ValidationError(AppError):
    """Raised for invalid user input or missing prerequisites."""


class ExternalToolError(AppError):
    """Raised when FFmpeg, ffprobe, yt-dlp, or Whisper fails."""


class AIServiceError(AppError):
    """Raised when calling an AI API fails or returns invalid output."""
