"""The static song database and title matching."""

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DATABASE_PATH = Path(__file__).with_name("data") / "songs_db.json"
_SUBTITLE_SEPARATOR = " / "


@dataclass(frozen=True, slots=True)
class Song:
    id: int
    name: str
    display_name: str
    composer: str
    is_collab: bool
    # Credited artists from mainland China, Hong Kong, Macau, or Taiwan, as
    # written in `composer` or `display_name` (a featured singer).
    chinese_artists: tuple[str, ...]
    bpm_ge_200: bool
    bpm_le_100: bool
    is_nb_ranger: bool
    # ~Extended Mix~ and ~Original Ver.~ tracks: the long cuts of a song.
    is_long_version: bool
    # SC level per button mode, for modes that have an SC chart.
    sc_levels: Mapping[str, int]

    @property
    def is_chinese_artist(self) -> bool:
        return bool(self.chinese_artists)


_LATIN_FOLDS = str.maketrans({"ø": "o", "ə": "e", "ß": "ss", "ł": "l", "đ": "d"})


def normalize(text: str) -> str:
    """Case-, width-, and accent-folded letters and digits of any script, so
    spacing, punctuation, and diacritic differences in a reading do not matter."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_LATIN_FOLDS)
    decomposed = unicodedata.normalize("NFKD", folded)
    return "".join(
        char
        for char in decomposed
        if not unicodedata.combining(char) and char.isalnum()
    )


class SongIndex:
    """Look songs up by any of their names."""

    def __init__(self, songs: list[Song], aliases: Mapping[int, list[str]]) -> None:
        # In database order, for listing songs with a property.
        self.songs = tuple(songs)
        self._by_title: dict[str, list[Song]] = {}
        for song in songs:
            for alias in {song.name, song.display_name, *aliases.get(song.id, [])}:
                matches = self._by_title.setdefault(normalize(alias), [])
                if song not in matches:
                    matches.append(song)

    @classmethod
    def load(cls, path: Path = DATABASE_PATH) -> "SongIndex":
        data = json.loads(path.read_text(encoding="utf-8"))
        songs: list[Song] = []
        aliases: dict[int, list[str]] = {}
        for item in data["songs"]:
            songs.append(
                Song(
                    id=item["id"],
                    name=item["name"],
                    display_name=item["display_name"],
                    composer=item["composer"],
                    is_collab=item["is_collab"],
                    chinese_artists=tuple(item["chinese_artists"]),
                    bpm_ge_200=item["bpm_ge_200"],
                    bpm_le_100=item["bpm_le_100"],
                    is_nb_ranger=item["is_nb_ranger"],
                    is_long_version=item["is_long_version"],
                    sc_levels=dict(item["sc_levels"]),
                )
            )
            aliases[item["id"]] = list(item["aliases"])
        return cls(songs, aliases)

    def resolve(self, title: str, composer: str | None = None) -> tuple[Song, ...]:
        """Songs this title can be. Among songs sharing a title, a composer
        narrows them; failing that, songs whose own name is exactly the title
        are preferred over ones that only match through a translation, then
        exact display names; otherwise all stay candidates."""
        candidates = self._by_title.get(normalize(title))
        if not candidates and _SUBTITLE_SEPARATOR in title:
            title = title.partition(_SUBTITLE_SEPARATOR)[0]
            candidates = self._by_title.get(normalize(title))
        if not candidates:
            return ()
        if len(candidates) == 1:
            return tuple(candidates)
        if composer and (wanted := normalize(composer)):
            narrowed = [
                song
                for song in candidates
                if (known := normalize(song.composer))
                and (wanted in known or known in wanted)
            ]
            if narrowed:
                return tuple(narrowed)
        exact = title.strip()
        for named in (
            [song for song in candidates if song.name == exact],
            [song for song in candidates if song.display_name == exact],
        ):
            if named:
                return tuple(named)
        return tuple(candidates)
