"""Sampling failures shared by workers and learners."""


class NonFiniteSampleError(RuntimeError):
    """A non-finite observation or reward invalidates the current rollout."""
