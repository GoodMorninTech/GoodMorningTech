import json

import re
import feedparser
import requests


def get_posts(choice):
    """Get the posts from different RSS feeds."""
    # Read the JSON file to get the variables and URL of the RSS feed, it looks like this
    # load the JSON file in the Flask app
    with open("rss.json") as f:
        rss = json.load(f)

    # Get the URL of the RSS feed
    url = rss[choice]["url"]
    # Get the feed
    feed = feedparser.parse(url)

    return feed.entries


def convert_posts(posts, source, limit=8, skip_urls=()):
    """Convert the posts to a dict, without fetching the ones in skip_urls"""
    # Get the data from the posts
    data = []
    for post in posts[:limit]:
        if post.link in skip_urls:
            continue
        link = re.sub(r"[^\x00-\x7F]+", "", post.link)
        raw = requests.get(f"https://parser.goodmorningtech.news/parse?url={link}")
        try:
            if raw.status_code != 200:
                print(
                    f"Error getting the data from {link}, status code: {raw.status_code}, request_link: {raw.url}"
                )
                continue
            raw = raw.json()
        except json.decoder.JSONDecodeError:
            print("Error decoding JSON")
            continue

        image = raw["lead_image_url"]
        title = raw["title"]
        description = raw["content"]
        if not description:
            print(f"Error getting the description from {link}")
            continue
        date = raw["date_published"]
        author = raw["author"]
        print(f"Parsed Title: {title}")

        # Check if the post is from today UTC, the date is in YYYY-MM-DDTHH:MM:SS.000Z format
        from datetime import datetime
        from time import sleep

        if not date or date[:10] == datetime.utcnow().strftime("%Y-%m-%d"):
            data.append(
                {
                    "title": title,
                    "description": description,
                    "url": post.link,
                    "thumbnail": image,
                    "author": author,
                    "source": source,
                }
            )
        else:
            continue
        sleep(1)

    return data


def get_news(choice, limit=8, skip_urls=()):
    """Get the news"""
    # Get the posts
    posts = get_posts(choice)
    # Convert the posts to a dict
    data = convert_posts(posts, source=choice, limit=limit, skip_urls=skip_urls)
    return data
