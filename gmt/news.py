import calendar
import json
import re
from datetime import datetime, timedelta, timezone
from time import sleep
from types import SimpleNamespace

import feedparser
import requests

PARSER_URL = "https://parser.goodmorningtech.news/parse"
# Articles published longer ago than this are not news anymore
MAX_AGE = timedelta(hours=24)


def get_posts(choice):
    """Get the posts from the RSS feed of a source in rss.json, newest first.

    Each post has a link and a published date.
    """
    with open("rss.json") as f:
        url = json.load(f)[choice]["url"]

    posts = [
        SimpleNamespace(link=entry.link, published=get_published(entry))
        for entry in feedparser.parse(url).entries
        if entry.get("link")
    ]
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(posts, key=lambda post: post.published or oldest, reverse=True)


def get_published(entry):
    """Get the publish date of an RSS entry in UTC, None if it doesn't have one"""
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), timezone.utc)


def convert_posts(posts, source, limit=8, skip_urls=()):
    """Convert the posts to a dict, without fetching the ones in skip_urls"""
    # Posts without a date are left out: they would come back as new every day
    cutoff = datetime.now(timezone.utc) - MAX_AGE
    posts = [post for post in posts if post.published and post.published >= cutoff]

    data = []
    for post in posts[:limit]:
        if post.link in skip_urls:
            continue
        link = re.sub(r"[^\x00-\x7F]+", "", post.link)
        try:
            response = requests.get(PARSER_URL, params={"url": link}, timeout=30)
            response.raise_for_status()
            raw = response.json()
        except (requests.RequestException, ValueError) as e:
            print(f"Error getting the data from {link}: {e}")
            continue

        if not raw.get("title") or not raw.get("content"):
            print(f"Error getting the title or description from {link}")
            continue
        print(f"Parsed Title: {raw['title']}")

        data.append(
            {
                "title": raw["title"],
                "description": raw["content"],
                "url": post.link,
                "thumbnail": raw.get("lead_image_url"),
                "author": raw.get("author"),
                "source": source,
            }
        )
        sleep(1)

    return data


def get_news(choice, limit=8, skip_urls=()):
    """Get the news"""
    # Get the posts
    posts = get_posts(choice)
    # Convert the posts to a dict
    data = convert_posts(posts, source=choice, limit=limit, skip_urls=skip_urls)
    return data
