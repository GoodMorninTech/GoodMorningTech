"""Flask commands.

This file contains Flask commands that can be executed from the command line.
They are run on a schedule by the scheduler container, see the crontab file.
"""

import datetime
import json
import random
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import arrow
from flask import Blueprint, render_template, current_app
from flask_mail import Message
from markdown import markdown
from mistralai import Mistral

from .. import mail, mongo
from ..extras import get_trending_repos, get_daily_coding_challenge, get_surprise
from ..news import get_news
from ..utils import post_webhook, random_language_greeting

bp = Blueprint("commands", __name__)

# The free Mistral plan has a separate limit for every model, and it's 0 for some, which
# makes every request fail with "Rate limit exceeded". Check the limits before changing it.
MISTRAL_MODEL = "ministral-8b-latest"
MISTRAL_REQUESTS_PER_MINUTE = 2
# Longer articles are cut off, to stay under the limit of tokens per minute
MAX_ARTICLE_LENGTH = 20000
# Once this many articles in a row fail every retry, Mistral is down for this run
MAX_CONSECUTIVE_FAILURES = 3
NEWS_PER_EMAIL = 8

last_query = None


def query(content):
    """Query the Mistral API with the given content string.

    Waits as long as needed to stay within the rate limit.
    """
    global last_query
    if last_query is not None:
        # a second extra, so the requests don't arrive slightly too early
        next_query = last_query + 60 / MISTRAL_REQUESTS_PER_MINUTE + 1
        time.sleep(max(0, next_query - time.monotonic()))
    last_query = time.monotonic()

    client = Mistral(api_key=current_app.config["MISTRAL_API_KEY"], timeout_ms=60000)
    chat_response = client.chat.complete(
        model=MISTRAL_MODEL, messages=[{"role": "user", "content": content}]
    )
    return chat_response.choices[0].message.content.strip()


def clean_article(text):
    """Remove the images and links from a Markdown article."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"https?://\S+", "", text)


def summarize(text):
    """Summarize an article, None if it fails repeatedly."""
    prompt = (
        "Summarize the following news article in two short sentences, of at most 20 words "
        "each. Only tell the main point, without lists of names, numbers or examples. "
        "Leave out ads and spam. Return only the summary as plain text, with no "
        "formatting, introduction, preamble, or closing statement.\n\n"
        + clean_article(text)[:MAX_ARTICLE_LENGTH]
    )
    for _ in range(3):
        try:
            summary = query(prompt)
            if summary:
                return summary
            print("Failed to summarize news, no text returned")
        except Exception as e:
            print(f"Failed to summarize news: {e}")
    return None


def get_current_time() -> str:
    """Return the current time.

    The function will round the time to 30 minutes. To ensure the email will be sent
    correctly.
    """
    return round_to_batch(arrow.utcnow())


def round_to_batch(moment) -> str:
    """Round down to the half hour, emails are only sent every 30 minutes."""
    return moment.replace(minute=30 if moment.minute >= 30 else 0).strftime("%H:%M")


def is_due(user, current_time) -> bool:
    """Whether the user wants an email today, in the batch of current_time."""
    now = arrow.now(user["timezone"])
    if now.isoweekday() not in [int(day) for day in user["frequency"]]:
        return False
    # Some timezones are 45 minutes off, those go to the batch before
    scheduled = now.replace(hour=int(user["time"]), minute=0).to("utc")
    return round_to_batch(scheduled) == current_time


def pick_news(news, sources) -> list:
    """Pick random articles, as equally distributed across the sources as possible."""
    random.shuffle(news)
    by_source = [[a for a in news if a["source"] == source] for source in sources]
    picked = []
    while len(picked) < NEWS_PER_EMAIL and any(by_source):
        for articles in by_source:
            if articles and len(picked) < NEWS_PER_EMAIL:
                picked.append(articles.pop())
    random.shuffle(picked)
    return picked


def wait_for_mail_server(attempts=3, timeout=10) -> None:
    """Check that the mail server accepts connections, before sending anything.

    Flask-Mail connects without a timeout, so an unreachable server blocks for over
    two minutes and the batch is lost. Nothing is sent here, so retrying is safe.
    """
    address = (current_app.config["MAIL_SERVER"], current_app.config["MAIL_PORT"])
    for attempt in range(1, attempts + 1):
        try:
            socket.create_connection(address, timeout=timeout).close()
            return
        except OSError as e:
            print(f"Mail server unreachable, attempt {attempt}/{attempts}: {e}")
            if attempt == attempts:
                raise
            time.sleep(1)


def send_newspaper(sources, extras, theme, emails) -> None:
    """Send the newspaper to everyone in emails, who all have the same settings."""
    news = mongo.db.articles.find(
        {
            "source": {"$in": sources},
            "date": {
                "$gte": datetime.datetime.utcnow()
                - datetime.timedelta(days=1, minutes=30)
            },
        }
    )
    posts = pick_news(list(news), sources)
    repos = get_trending_repos() if "repositories" in extras else None
    coding_challenge = (
        get_daily_coding_challenge() if "codingchallenge" in extras else None
    )
    surprise = get_surprise() if "surprise" in extras else None

    if not any([posts, repos, coding_challenge, surprise]):
        raise RuntimeError(f"there is nothing to send from {', '.join(sources)}")

    msg = Message(
        "Good Morning Tech",
        sender=("Good Morning Tech", current_app.config["MAIL_USERNAME"]),
        bcc=emails,
        html=render_template(
            "general/news.html",
            posts=posts,
            theme=theme,
            markdown=markdown,
            domain_name=current_app.config["DOMAIN_NAME"],
            repos=repos,
            coding_challenge=coding_challenge,
            surprise=surprise,
            random_language_greeting=random_language_greeting(),
        ),
    )
    mail.send(msg)


def finish(name, errors) -> None:
    """Report the errors, and exit with an error code if there are any."""
    if not errors:
        print(f"{name}: done")
        return
    message = f"{name}: {len(errors)} error(s)\n" + "\n".join(errors)
    print(message)
    post_webhook(current_app.config["CRON_JOB_WEBHOOK"], message)
    sys.exit(1)


@bp.cli.command()
def send_emails() -> None:
    """Send the emails.

    The function will send the emails containing the rendered template of the daily news
    to every confirmed user in the database.
    """
    # Before anything slow, so a late start doesn't skip the batch
    current_time = get_current_time()
    post_webhook(current_app.config["CRON_JOB_WEBHOOK"], "Sending email batch")
    print(f"Sending email batch of {current_time} UTC")
    errors = []

    # Users with the same settings get the same email
    configs = {}
    for user in mongo.db.users.find({"confirmed": True}):
        try:
            if is_due(user, current_time):
                config = (tuple(user["news"]), tuple(user["extras"]), user["theme"])
                configs.setdefault(config, []).append(user["email"])
        except Exception as e:
            errors.append(f"User {user['_id']} has invalid settings: {e!r}")

    amount = sum(len(emails) for emails in configs.values())
    print(f"Email will be sent to: {amount} User{'s' if amount != 1 else ''}")

    if configs:
        # Flask-Mail has no timeout of its own
        socket.setdefaulttimeout(60)
        try:
            wait_for_mail_server()
        except OSError as e:
            errors.append(f"Nobody got the email, mail server is unreachable: {e}")
            configs = {}

    for (sources, extras, theme), emails in configs.items():
        try:
            send_newspaper(list(sources), extras, theme, emails)
        except Exception as e:
            errors.append(f"{len(emails)} user(s) got no email: {e!r}")

    finish("Sending emails", errors)


def fetch_news(source, skip_urls):
    """Fetch the news of a source. Returns the news and the error, if there is one."""
    try:
        return get_news(source, 16, skip_urls=skip_urls), None
    except Exception as e:
        return [], f"Failed to fetch {source}: {e!r}"


@bp.cli.command()
def summarize_news():
    """Summarize the news."""
    post_webhook(current_app.config["CRON_JOB_WEBHOOK"], "Summarizing news")
    errors = []

    # Articles stay for longer than they can be in the news, or they would be added again
    mongo.db.articles.delete_many(
        {
            "source": {"$ne": "gmt"},
            "date": {"$lt": datetime.datetime.utcnow() - datetime.timedelta(days=3)},
        }
    )
    known_urls = {
        news["url"] for news in mongo.db.articles.find({"source": {"$ne": "gmt"}})
    }

    with open("rss.json") as f:
        sources = [key for key in json.load(f) if not key.startswith("_")]
    # Fetching is all waiting on the network, so fetch every source at once
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        fetched = list(pool.map(lambda source: fetch_news(source, known_urls), sources))

    # Take turns between the sources, so all of them have news if Mistral stops working
    queue = []
    for source, (raw_news, error) in zip(sources, fetched):
        print(f"{source}: {len(raw_news)} new articles")
        if error:
            errors.append(error)
        queue += list(enumerate(raw_news[:8]))
    queue.sort(key=lambda item: item[0])

    failures = 0
    summarized = 0
    for _, news in queue:
        summary = summarize(news["description"])
        if not summary:
            errors.append(f"Failed to summarize {news['url']}")
            failures += 1
            if failures >= MAX_CONSECUTIVE_FAILURES:
                errors.append("Mistral keeps failing, skipped the rest of the news")
                break
            continue
        failures = 0
        mongo.db.articles.insert_one(
            {
                "title": news["title"],
                "description": summary,
                "url": news["url"],
                "author": news["author"],
                "thumbnail": news["thumbnail"],
                "date": datetime.datetime.now(datetime.timezone.utc),
                "source": news["source"].lower(),
                "formatted_source": news["source"],
            }
        )
        summarized += 1
        print(f"Summarized: {news['title']} ({len(summary)} characters)")

    print(f"Summarized {summarized} of {len(queue)} articles")
    finish("Summarizing news", errors)
