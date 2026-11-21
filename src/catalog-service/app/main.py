import os
import time
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Integer, String, create_engine, or_, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./catalog.db")
MUSICBRAINZ_URL = "https://musicbrainz.org/ws/2/recording"
USER_AGENT = "ToneAtlas/0.4 (university project)"
MUSICBRAINZ_PAUSE_SECONDS = 1.1
MAX_IMPORT = 10

engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Song(Base):
    __tablename__ = "songs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mbid: Mapped[Optional[str]] = mapped_column(String(36), unique=True, nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    artist: Mapped[str] = mapped_column(String(300))
    album: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class SongOut(BaseModel):
    id: int
    mbid: Optional[str] = None
    title: str
    artist: str
    album: Optional[str] = None
    year: Optional[int] = None

    model_config = {"from_attributes": True}


class Candidate(BaseModel):
    mbid: str
    title: str
    artist: str
    album: Optional[str] = None
    year: Optional[int] = None
    length_seconds: Optional[int] = None
    tags: list[str] = []
    already_imported: bool = False


class ImportRequest(BaseModel):
    mbids: list[str] = Field(..., min_length=1, max_length=MAX_IMPORT)


SAMPLE_SONGS = [
    ("Wish You Were Here", "Pink Floyd", "Wish You Were Here", 1975),
    ("Comfortably Numb", "Pink Floyd", "The Wall", 1979),
    ("Californication", "Red Hot Chili Peppers", "Californication", 1999),
    ("Under the Bridge", "Red Hot Chili Peppers", "Blood Sugar Sex Magik", 1991),
    ("Back in Black", "AC/DC", "Back in Black", 1980),
    ("Smoke on the Water", "Deep Purple", "Machine Head", 1972),
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(
    title="ToneAtlas catalog service",
    description="Catálogo de canciones de ToneAtlas, con datos de MusicBrainz.",
    version="0.4.0",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {"status": "ok", "service": "catalog"}


@app.get("/songs", response_model=list[SongOut])
def list_songs(q: str = ""):
    stmt = select(Song).order_by(Song.artist, Song.title)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Song.title.ilike(like), Song.artist.ilike(like)))
    with Session(engine) as session:
        return session.scalars(stmt).all()


@app.get("/songs/musicbrainz", response_model=list[Candidate])
def search_musicbrainz(
    title: str = "",
    artist: str = "",
    limit: int = Query(25, ge=1, le=50),
):
    """Search MusicBrainz without saving anything, so the user can choose what to import."""
    query = musicbrainz_query(title, artist)
    if not query:
        raise HTTPException(status_code=422, detail="Write a title, an artist or both")
    data = call_musicbrainz(MUSICBRAINZ_URL, {"query": query, "limit": limit})
    candidates = [parse_candidate(rec) for rec in data.get("recordings", [])]

    with Session(engine) as session:
        known = set(session.scalars(select(Song.mbid).where(Song.mbid.in_([c.mbid for c in candidates]))))
    for candidate in candidates:
        candidate.already_imported = candidate.mbid in known
    return candidates


@app.get("/songs/{song_id}", response_model=SongOut)
def get_song(song_id: int):
    with Session(engine) as session:
        song = session.get(Song, song_id)
        if song is None:
            raise HTTPException(status_code=404, detail="Song not found")
        return song


@app.delete("/songs/{song_id}", status_code=204)
def delete_song(song_id: int):
    with Session(engine) as session:
        song = session.get(Song, song_id)
        if song is None:
            raise HTTPException(status_code=404, detail="Song not found")
        session.delete(song)
        session.commit()


@app.post("/songs/seed")
def seed_songs():
    created = 0
    with Session(engine) as session:
        for title, artist, album, year in SAMPLE_SONGS:
            exists = session.scalar(select(Song).where(Song.title == title, Song.artist == artist))
            if exists is None:
                session.add(Song(title=title, artist=artist, album=album, year=year))
                created += 1
        session.commit()
    return {"created": created}


@app.post("/songs/import")
def import_from_musicbrainz(request: ImportRequest):
    """Import only the recordings the user selected, looking each one up in MusicBrainz by its MBID."""
    created, skipped = [], 0
    with Session(engine) as session:
        for index, mbid in enumerate(dict.fromkeys(request.mbids)):
            if session.scalar(select(Song).where(Song.mbid == mbid)) is not None:
                skipped += 1
                continue
            if index > 0:
                time.sleep(MUSICBRAINZ_PAUSE_SECONDS)
            rec = call_musicbrainz(f"{MUSICBRAINZ_URL}/{mbid}", {"inc": "artist-credits+releases+release-groups"})
            song = Song(**parse_recording(rec))
            session.add(song)
            session.flush()
            created.append(song)
        session.commit()
        return {"created": [SongOut.model_validate(song) for song in created], "skipped": skipped}


def call_musicbrainz(url: str, params: dict) -> dict:
    try:
        response = httpx.get(
            url,
            params={**params, "fmt": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="Recording not found in MusicBrainz")
        if response.status_code == 400:
            raise HTTPException(status_code=422, detail="MusicBrainz did not accept that id")
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(status_code=502, detail=f"MusicBrainz is not reachable: {error}")


def quote(text: str) -> str:
    return '"' + text.strip().replace("\\", "\\\\").replace('"', '\\"') + '"'


def musicbrainz_query(title: str, artist: str) -> str:
    parts = []
    if title.strip():
        parts.append(f"recording:{quote(title)}")
    if artist.strip():
        parts.append(f"artist:{quote(artist)}")
    return " AND ".join(parts)


def parse_recording(rec: dict) -> dict:
    credit = rec.get("artist-credit") or []
    release = (rec.get("releases") or [{}])[0]
    date = rec.get("first-release-date") or release.get("date") or ""
    return {
        "mbid": rec["id"],
        "title": rec["title"],
        "artist": credit[0].get("name", "Unknown") if credit else "Unknown",
        "album": release.get("title"),
        "year": int(date[:4]) if date[:4].isdigit() else None,
    }


def parse_candidate(rec: dict) -> Candidate:
    release = (rec.get("releases") or [{}])[0]
    group = release.get("release-group") or {}
    tags = [group.get("primary-type"), *(group.get("secondary-types") or [])]
    if rec.get("disambiguation"):
        tags.append(rec["disambiguation"])
    if rec.get("video"):
        tags.append("Video")
    length = rec.get("length")
    return Candidate(
        **parse_recording(rec),
        length_seconds=round(length / 1000) if isinstance(length, int) else None,
        tags=[tag for tag in tags if tag],
    )
