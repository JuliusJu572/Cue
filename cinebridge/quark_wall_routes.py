"""Same-origin endpoints for the personal Quark poster wall."""

from typing import Annotated, Literal

from fastapi import Response
from pydantic import BaseModel, ConfigDict, Field

from .quark import FID

Uid = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Fid = Annotated[str, Field(pattern=FID)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Source(Body):
    folder: Fid = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)
    kind: Literal["auto", "movie", "series", "documentary", "creator"] = "auto"


class Preferences(Body):
    auto: bool = True
    online: bool = True
    sources: list[Source] = Field(default_factory=list, max_length=40)
    pinned: list[Source] = Field(default_factory=list, max_length=40)


Tag = Annotated[str, Field(min_length=1, max_length=24, pattern=r"^[^<>\r\n\x00-\x1f]+$")]


class Tags(Body):
    genres: list[Tag] = Field(default_factory=list, max_length=12)
    languages: list[Tag] = Field(default_factory=list, max_length=12)


class Refresh(Body):
    automatic: bool = False
    config: Preferences | None = None


class Search(Body):
    title: str = Field(min_length=1, max_length=60)


class Match(Body):
    token: str = Field(pattern=r"^(?:[0-9a-f]{32})?$")


class Annotation(Body):
    fid: Fid
    topic: str | None = Field(default=None, min_length=1, max_length=160)
    season: int | None = Field(default=None, ge=0, le=99)
    episode: int | None = Field(default=None, ge=1, le=9999)


class SeasonLookup(Body):
    retry: bool = False


class Edition(Body):
    fid: Fid


class Progress(Body):
    fid: Fid
    seconds: float = Field(ge=0, le=604800)
    duration: float = Field(ge=0, le=604800)
    done: bool = False


def mount_wall(router, cinema):
    @router.get("/library")
    def index(revision: str = ""):
        filling = cinema.library.transfers.resume()
        return dict(cinema.wall(revision), filling=filling)

    @router.post("/library/scan")
    def refresh(body: Refresh):
        config = body.config.model_dump() if body.config else None
        if config and any(source["folder"] == "0" for source in [*config["sources"], *config["pinned"]]):
            raise ValueError("请指定影视文件夹，不能直接扫描整个网盘")
        return cinema.start(automatic=body.automatic, config=config)

    @router.post("/library/tags")
    def tag_batch():
        return cinema.tag_batch()

    @router.post("/library/item/{uid}/tags")
    def save_tags(uid: Uid, body: Tags):
        return cinema.save_tags(
            uid, {key: list(dict.fromkeys(values)) for key, values in body.model_dump().items() if values}
        )

    @router.post("/library/stop")
    def stop():
        return cinema.stop()

    @router.get("/library/item/{uid}")
    def item(uid: Uid):
        return cinema.item(uid)

    @router.post("/library/item/{uid}/subtitle-versions")
    def subtitle_versions(uid: Uid, body: Edition):
        return cinema.subtitle_versions(uid, body.fid)

    @router.post("/library/item/{uid}/seasons")
    def seasons(uid: Uid, body: SeasonLookup | None = None):
        return cinema.seasons.load(uid, retry=bool(body and body.retry))

    @router.post("/library/item/{uid}/info")
    def info(uid: Uid):
        return cinema.info(uid)

    @router.post("/library/item/{uid}/search")
    def search(uid: Uid, body: Search):
        return cinema.options_for(uid, body.title)

    @router.post("/library/item/{uid}/match")
    def match(uid: Uid, body: Match):
        return cinema.match(uid, body.token)

    @router.post("/library/item/{uid}/annotate")
    def annotate(uid: Uid, body: Annotation):
        return cinema.annotate(uid, **body.model_dump())

    @router.post("/library/item/{uid}/progress")
    def progress(uid: Uid, body: Progress):
        return cinema.progress(uid, body.fid, body.seconds, body.duration, body.done)

    @router.get("/poster/{ref}")
    def poster(ref: Uid):
        image, mime = cinema.poster(ref)
        return Response(image, media_type=mime, headers={"Cross-Origin-Resource-Policy": "same-origin"})
