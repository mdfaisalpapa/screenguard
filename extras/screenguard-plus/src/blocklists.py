"""Curated category blocklists for one-click web filtering."""

CATEGORIES: dict[str, dict] = {
    "social_media": {
        "label": "Social Media",
        "domains": [
            "instagram.com",
            "tiktok.com",
            "snapchat.com",
            "facebook.com",
            "x.com",
            "twitter.com",
            "reddit.com",
            "threads.net",
            "pinterest.com",
        ],
    },
    "gaming": {
        "label": "Gaming",
        "domains": [
            "roblox.com",
            "steampowered.com",
            "steamcommunity.com",
            "epicgames.com",
            "minecraft.net",
            "twitch.tv",
            "crazygames.com",
            "poki.com",
            "itch.io",
        ],
    },
    "video_streaming": {
        "label": "Video & Streaming",
        "domains": [
            "youtube.com",
            "youtu.be",
            "netflix.com",
            "primevideo.com",
            "hotstar.com",
            "disneyplus.com",
            "hulu.com",
            "vimeo.com",
            "dailymotion.com",
        ],
    },
    "messaging": {
        "label": "Chat & Messaging",
        "domains": [
            "discord.com",
            "discordapp.com",
            "web.whatsapp.com",
            "web.telegram.org",
            "t.me",
            "signal.org",
        ],
    },
    "ai_chat": {
        "label": "AI Chatbots",
        "domains": [
            "chatgpt.com",
            "character.ai",
            "janitorai.com",
            "perplexity.ai",
            "claude.ai",
            "gemini.google.com",
        ],
    },
}
