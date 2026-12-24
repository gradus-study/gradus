"""
SearXNG 搜索意图分类 —— 分类依据（数据层，与 searxng_bridge.py 解耦）

本模块只描述「分类体系」本身，不含任何 HTTP / 模型调用逻辑：
  - CATEGORIES   : 分类代码 -> 判据（en 供模型，zh 供人读；同一事实源）
  - CLASSIFIER_INSTRUCTIONS : 投给 TypeSafe choice 问题的指令
  - build_criteria()        : 产出 {code: 判据}，直接填 TypeSafe 的 criteria
  - human_readable_table()  : 人读对照表（排错用）

解耦目的：
  1. 改分类体系 / 判据时只动本文件，bridge 零改动；
  2. bridge 只负责「把 state 丢给模型、把答案拉回来」，不内嵌任何 prompt 文本。

设计依据（对齐 settings.yml）：
  分类键 = SearXNG categories 代码，与 settings.yml 的 categories_as_tabs 及
  各 engine 的 categories 字段一致，避免路由到不存在的分类导致空结果。
  原 searxng_bridge.py 内 CLASSIFIER_PROMPT 已列出这一整套分类，
  本文件是其结构化搬运（判据文字逐条对齐，非重写）。
"""
# MIT-licensed project file (not derived from DeepTutor sources).

# ============================================================================
# 1. 分类判据（唯一事实源）
# ============================================================================
CATEGORIES: dict[str, dict[str, str]] = {
    "general": {
        "zh": "通用网络搜索、博客、教程、百科知识、维基百科、微信公众号文章、一般参考资料。",
        "en": "all-purpose web search, blogs, tutorials, encyclopedic knowledge, "
              "Wikipedia, WeChat articles, general reference.",
    },
    "images": {
        "zh": "明确想要图片、照片、壁纸、图库、表情包、CC 授权图片（动漫插画走 pixiv）。",
        "en": "images, photos, wallpapers, stock images, memes, creative commons "
              "images (not anime-style art - see pixiv).",
    },
    "videos": {
        "zh": "想要视频、直播、录像、视频片段、电视节目、番剧（bilibili/YouTube/niconico/AcFun）。",
        "en": "videos, live streams, recordings, clips, TV shows, anime episodes "
              "(bilibili, YouTube, niconico, AcFun).",
    },
    "news": {
        "zh": "近期新闻、时事、突发报道、新闻文章。",
        "en": "recent news, current events, breaking stories, news articles.",
    },
    "map": {
        "zh": "地图、位置、导航、路线。",
        "en": "maps, locations, navigation, directions.",
    },
    "music": {
        "zh": "音频、歌曲、播客、专辑、音乐内容。求歌词走 lyrics；明确要视频走 videos。",
        "en": "audio, songs, podcasts, albums. Lyrics -> lyrics; explicit video -> videos.",
    },
    "it": {
        "zh": "IT、编程、编码、软件、硬件、技术支持、排障。含：代码仓与开源项目"
              "（GitHub/GitLab/Codeberg），包与依赖（npm/crates.io/PyPI/Docker Hub/AUR/"
              "packagist），问答社区（Stack Overflow/Ask Ubuntu/ServerFault/Reddit 技术版/"
              "Hacker News/Lobsters），官方文档与系统 wiki（Arch Wiki/NixOS Wiki/Gentoo Wiki/"
              "MDN/Microsoft Learn）。不含技术产品的评测、服务对比、商家口碑——那些属于"
              "general 或 social media。",
        "en": "information technology, programming, coding, software, hardware, tech "
              "support, troubleshooting, code repos & open source (GitHub, GitLab, "
              "Codeberg), package registries (npm, crates.io, PyPI, Docker Hub, packagist), "
              "Q&A and developer communities (Stack Overflow, Ask Ubuntu, ServerFault, "
              "Reddit tech subs, Hacker News, Lobsters), official docs & system wikis "
              "(Arch Wiki, NixOS Wiki, Gentoo Wiki, MDN, Microsoft Learn). "
              "NOT product reviews / vendor comparisons / community opinions.",
    },
    "science": {
        "zh": "学术研究、论文、科学理论、形式化知识、数学、物理、化学、生物、医学文献。"
              "含：arXiv（尤其数学/物理/通信工程预印本）、IEEE/ACM、Google Scholar、"
              "Semantic Scholar、OpenAlex、Crossref、PubMed/Europe PMC（临床医学）、"
              "Springer。查文献、找 paper、要引用一律归此类。",
        "en": "academic research, papers, scientific theories, formal knowledge, math, "
              "physics, chemistry, biology, medical literature. Includes arXiv (math / "
              "physics / comms engineering preprints), IEEE/ACM, Google Scholar, "
              "Semantic Scholar, OpenAlex, Crossref, PubMed / Europe PMC (clinical "
              "medicine), Springer. Finding papers or citations -> this category.",
    },
    "files": {
        "zh": "自由许可的媒体文件（Wikimedia Commons）。不含普通文档下载或 PDF。",
        "en": "freely licensed media files (Wikimedia Commons). "
              "Not for regular document downloads or PDFs.",
    },
    "books": {
        "zh": "图书搜索、图书馆目录、电子书、阅读（Open Library）。",
        "en": "book search, library catalogs, ebooks, reading (Open Library).",
    },
    "apps": {
        "zh": "手机应用下载、Android APK（apkmirror）、iOS App Store。",
        "en": "mobile app downloads, Android APK (apkmirror), iOS App Store.",
    },
    "movies": {
        "zh": "电影信息、评分、影评、演职员（IMDb/TMDb/烂番茄）。不是播放视频，播放走 videos。",
        "en": "movie information, ratings, reviews, cast and crew (IMDb, TMDb, "
              "Rotten Tomatoes). Not for playback - use videos.",
    },
    "weather": {
        "zh": "天气预报、实时天气、气温。",
        "en": "weather forecasts, current conditions, temperature.",
    },
    "dictionaries": {
        "zh": "词源、词根、释义、多语词条（Etymonline、Wiktionary）。",
        "en": "word etymology, origins, definitions, multilingual entries "
              "(Etymonline, Wiktionary).",
    },
    "lyrics": {
        "zh": "歌词（Genius）。",
        "en": "song lyrics (Genius).",
    },
    "software wikis": {
        "zh": "软件/游戏官方文档 wiki，如 Arch Wiki、Minecraft Wiki、Microsoft Learn 文档。"
              "技术排障问题走 it。",
        "en": "official documentation wikis for software/games, e.g. Arch Linux Wiki, "
              "Minecraft Wiki, Microsoft Learn. Tech support questions -> it.",
    },
    "packages": {
        "zh": "软件包、容器镜像、Python 包（Docker Hub/PyPI）。",
        "en": "software packages, container images, Python packages (Docker Hub, PyPI).",
    },
    "icons": {
        "zh": "SVG 图标、图标下载（SVGrepo/UXWing）。",
        "en": "SVG icons, icon downloads (SVGrepo, UXWing).",
    },
    "pixiv": {
        "zh": "动漫/漫画风格插画、同人图，特指 Pixiv。",
        "en": "anime/manga-style illustrations, doujin art, Pixiv specifically.",
    },
    "social media": {
        "zh": "社交平台、论坛、社区（Reddit/Twitter/微博/知乎等）。",
        "en": "social platforms, forums, communities (Reddit, Twitter, Weibo, Zhihu).",
    },
}

# 允许 bridge 透传给 SearXNG 的分类（防止模型幻觉出非法分类）。
ALLOWED_CATEGORIES: frozenset[str] = frozenset(CATEGORIES.keys())

# 不追加通用兜底分类的类目（媒体类）。
# 依据实测：本实例中 images 单查前 6 条全为 pixiv 图片（带 img_src），
# 一旦并入 general，前 6 条全被 bing/google/yandex 的网页结果占据，
# 媒体结果被挤出视野。videos / pixiv 同理。故这三类保持单标签。
# 其余类目（it/weather/dictionaries/books/movies/map/software wikis 等）
# 在本实例中单查结果极少甚至为 0（如 weather=0、dictionaries=0、it=6），
# 必须并入 general 才有可用结果——这也正是原 v4 多标签 prompt 的本意
# （it,general / general,social media）。
NO_BROADEN_CATEGORIES: frozenset[str] = frozenset({"images", "videos", "pixiv"})

# ============================================================================
# 2. TypeSafe choice 问题指令
#    实测：中文指令 + 中文判据 对中英混合 query 校准最佳（Kev-4b）。
# ============================================================================
CLASSIFIER_INSTRUCTIONS = (
    "你是搜索引擎的搜索意图分类器。阅读用户的搜索查询，选出唯一最匹配的搜索分类。"
    "优先选择明确匹配的最具体分类；仅当确实没有具体分类适用时才退回 general。"
    "中文查询也一律用英文分类键作答。"
    "特别注意：it 类目专指代码、报错、命令行、依赖包、代码仓库、系统配置与软件排障。"
    "中文查询若只是概念解释、原理讲解、技术综述、产品参数对比、行业资讯或选购推荐，"
    "一律归 general，不要归 it。例如：'深度学习框架 对比' -> general；"
    "'卷积神经网络 原理' -> general 或 science；'量化交易策略' -> general；"
    "而 'npm 安装报错 ERR 4058' -> it；'vscode 插件 配置' -> it。"
)

# ============================================================================
# 3. 兜底与多标签
# ============================================================================
# 当模型的 choice 不在 ALLOWED_CATEGORIES 内时（理论上不该发生）退回此分类。
ABSTAIN_CATEGORY = "general"

# 说明：实测 Kev-4b 的 choice 恒等于 probabilities 的 argmax。
# 低置信度（如无主题闲聊 query 降到 0.2~0.3）并不代表方向错误——
# argmax 往往仍指向正确分类，故 bridge 默认不做「低置信丢 general」，
# 而是直接采用 argmax。此常量仅供调用方参考阈值语义。
LOW_CONFIDENCE_HINT = 0.4


class ClassifierPrompt:
    """Build the JEV criteria payload and a human-readable debug table."""

    @staticmethod
    def build_criteria(lang: str = "zh") -> dict[str, str]:
        """Return criteria keyed by the SearXNG category code."""
        if lang == "en":
            return {code: meta["en"] for code, meta in CATEGORIES.items()}
        if lang == "bi":
            return {
                code: f"{meta['zh']} {meta['en']}"
                for code, meta in CATEGORIES.items()
            }
        return {code: meta["zh"] for code, meta in CATEGORIES.items()}

    @staticmethod
    def human_readable_table() -> str:
        """Render the category criteria for local debugging."""
        return "\n".join(
            f"{code:16s} {meta['zh']}" for code, meta in CATEGORIES.items()
        )


if __name__ == "__main__":
    print(f"共 {len(CATEGORIES)} 个分类：")
    print(ClassifierPrompt.human_readable_table())
