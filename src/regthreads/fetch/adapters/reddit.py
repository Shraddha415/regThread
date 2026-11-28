"""Reddit adapter: see `feeds.py`. Never reads, stores or logs an author."""

from regthreads.fetch.adapters.feeds import RedditAdapter

__all__ = ["RedditAdapter"]
