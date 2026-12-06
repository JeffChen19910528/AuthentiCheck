"""Errors whose message is safe to show to the person who uploaded the file."""
from i18n.translations import t


class AnalysisError(ValueError):
    """An expected, user-actionable failure. ``key`` is a translation key, so
    each front-end can show it in the user's language. Any other exception is
    treated as internal and its details are never sent to the browser."""

    def __init__(self, key: str, **params):
        self.key = key
        self.params = params
        super().__init__(t("en", key, **params))

    def message(self, lang: str) -> str:
        return t(lang, self.key, **self.params)
