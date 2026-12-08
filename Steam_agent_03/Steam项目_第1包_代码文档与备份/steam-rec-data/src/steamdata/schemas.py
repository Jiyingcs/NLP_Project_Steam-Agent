"""五张表的字段定义（唯一事实来源）。

下游同学拿 `DATA_DICTIONARY` 就能知道每个字段是什么、口径是什么、空值代表什么。
导出时用它来统一列顺序和 dtype，CSV / Parquet 两份文件列完全一致。
"""
from __future__ import annotations

# 缺失值口径统一为：NULL = 没抓到；0 = 确实是零。CSV 里 NULL 写成空字符串。
GAMES = {
    "appid": "Int64",          # Steam AppID，全表主键
    "name": "string",          # 商店页名称
    "type": "string",          # 只保留 game
    "is_free": "boolean",      # 免费游戏（F2P）
    "price_cny": "float",      # 当前价格(元)，免费=0.0，未定价=NaN
    "price_initial_cny": "float",  # 原价(元)
    "discount_pct": "Int64",   # 当前折扣百分比，无折扣=0
    "release_date": "string",  # YYYY-MM-DD；Steam 未公布时为 ""
    "release_year": "Int64",
    "developers": "string",    # 多个用 | 分隔
    "publishers": "string",
    "genres": "string",        # 官方品类，多个用 | 分隔
    "categories": "string",    # 官方分类（单人/多人/成就…），| 分隔
    "tags": "string",          # 用户标签原始串：名称:票数 用 | 分隔
    "tag_names": "string",     # 只取标签名，| 分隔（便于下游 groupby）
    "tag_count": "Int64",      # 标签数量
    "tag_top1": "string",      # 票数最高的标签
    "supported_languages_n": "Int64",  # 支持语言数量
    "has_schinese": "boolean",         # 支持简体中文
    "metacritic_score": "Int64",       # 媒体评分，无=NaN
    "required_age": "Int64",
    "is_early_access": "boolean",
    "is_vr": "boolean",                # 已按配置过滤，此处仅留痕
    "is_adult": "boolean",             # 同上
    "short_description": "string",
    "detail_desc_len": "Int64",        # 详情描述字符数（做向量时用来判断信息量）
    "header_image": "string",
    "fetched_at": "string",            # ISO8601 UTC
}

GAME_STATS = {
    "appid": "Int64",
    "ts": "string",                 # 抓取时刻 ISO8601 UTC
    "owners_min": "Int64",          # SteamSpy 估算销量下界
    "owners_max": "Int64",          # 上界
    "owners_mid": "float",          # 区间几何中点，做连续特征用
    "ccu_now": "Int64",             # 实时在线人数
    "review_total": "Int64",        # 累计评论数
    "review_positive": "Int64",
    "review_negative": "Int64",
    "review_ratio": "float",        # 原始好评率
    "bayes_ratio": "float",         # 同标签分层先验收缩后的好评率（口径见文档）
    "wilson_lower": "float",        # 好评率 95% 置信下界
    "review_agg_level": "string",   # exact/aggregate/grade/total/none —— 数据粒度，见文档
    "review_agg_source": "string",  # appreviews/storepage/appdetails
    "review_scope": "string",       # all_languages/storepage_language/storepage_unspecified/unspecified
    "review_ratio_estimated": "boolean",  # true = 好评率是估算的，别当精确值用
    "avg_playtime_forever": "Int64",   # 分钟
    "median_playtime_forever": "Int64",
    "price_per_hour": "float",      # 元/小时，靠 median_playtime 算，缺失则 NaN
    "sources_ok": "string",         # 成功来源，如 "store|spy|ccu"
    "sources_failed": "string",
}

REVIEWS = {
    "review_id": "string",          # Steam recommendationid
    "appid": "Int64",
    "language": "string",           # schinese / english / ...
    "voted_up": "boolean",          # 是否推荐
    "playtime_forever": "Int64",    # 写评论时的总时长（分钟）
    "playtime_at_review": "Int64",  # 写这条评论时的时长（分钟）——判断"是否真玩过"
    "votes_up": "Int64",            # 这条评论被多少人认为有用
    "votes_funny": "Int64",
    "weighted_vote_score": "float", # Steam 内部质量分
    "written_during_early_access": "boolean",
    "steam_purchase": "boolean",    # false = 用 key 激活（可能是免费 key / 评测号）
    "received_for_free": "boolean",
    "review_len": "Int64",          # 正文字符数
    "review_text": "string",
    "created_at": "string",         # 评论时间 ISO8601 UTC
    "updated_at": "string",
    "suspicion_score": "float",     # 0~1，刷评可疑度（规则见文档）
    "fetched_at": "string",
}

REVIEW_SNAPSHOT = {
    "appid": "Int64",
    "snapshot_date": "string",      # YYYY-MM-DD
    "total_reviews": "Int64",
    "total_positive": "Int64",
    "total_negative": "Int64",
    "ratio_all": "float",           # 历史累计好评率
    "recent_total": "Int64",        # filter=recent 返回的近 30 天评论数
    "recent_positive": "Int64",
    "ratio_recent": "float",        # 近 30 天好评率
    "trend_delta": "float",         # ratio_recent - ratio_all，正数=口碑变好
    "fetched_at": "string",
}

TAG_COOCCUR = {
    "tag_a": "string",
    "tag_b": "string",
    "cooc": "Int64",        # 同时带两个标签的游戏数
    "n_a": "Int64",         # 带 tag_a 的游戏数
    "n_b": "Int64",
    "pmi": "float",         # 点互信息，>0 表示常一起出现
    "jaccard": "float",
}

TAG_STATS = {
    "tag": "string",
    "n_games": "Int64",     # 带该标签的游戏数
    "idf": "float",         # log(N / n_games)
    "n_games_in_sample": "Int64",
}

TAG_ALIAS = {
    "alias": "string",      # 原始标签名（已小写归一）
    "canonical": "string",  # 标准标签名
    "lang": "string",
}

# 用户侧：游戏库 + 画像。来源可能是本地 Steam（无网络）或 Web API。
USER_LIBRARY = {
    "steamid": "string",
    "appid": "Int64",
    "playtime_forever": "Int64",   # 分钟
    "playtime_2wks": "Int64",      # 近两周（分钟），用于"当下兴趣"
    "last_played": "Int64",        # unix 时间戳，本地源才有
    "in_catalog": "boolean",       # 是否在我们抓的游戏库里（决定画像覆盖率）
    "source": "string",            # local_vdf / web_api
}

USER_PROFILE = {
    "steamid": "string",
    "tag": "string",
    "weight": "float",             # 长期品味，单位向量，sum(weight^2)=1
    "weight_recent": "float",      # 近两周兴趣，同一套校正
    "n_games": "Int64",            # 该标签下用户玩过的游戏数
    "weighted_hours": "float",     # 校正后的加权时长（不是真实小时数）
    "coverage": "float",           # 画像覆盖率：命中 catalog 的游戏 / 总拥有游戏
    "confidence": "float",         # 0~1，低于 0.3 不要当强信号用
}

PROFILE_META = {
    "steamid": "string",
    "n_owned": "Int64",
    "n_covered": "Int64",
    "coverage": "float",
    "confidence": "float",
    "total_hours": "float",
    "top_tags": "string",
    "note": "string",
}

TABLES = {
    "games": GAMES,
    "game_stats": GAME_STATS,
    "reviews": REVIEWS,
    "review_snapshot": REVIEW_SNAPSHOT,
    "tag_cooccur": TAG_COOCCUR,
    "tag_stats": TAG_STATS,
    "tag_alias": TAG_ALIAS,
    "user_library": USER_LIBRARY,
    "user_profile": USER_PROFILE,
    "profile_meta": PROFILE_META,
}

DATA_DICTIONARY = {
    "games": GAMES,
    "game_stats": GAME_STATS,
    "reviews": REVIEWS,
    "review_snapshot": REVIEW_SNAPSHOT,
    "tag_cooccur": TAG_COOCCUR,
    "tag_stats": TAG_STATS,
    "tag_alias": TAG_ALIAS,
    "user_library": USER_LIBRARY,
    "user_profile": USER_PROFILE,
    "profile_meta": PROFILE_META,
}


def empty_df(name: str):
    import pandas as pd

    cols = TABLES[name]
    return pd.DataFrame({c: pd.Series(dtype=t.replace("Int64", "Int64")) for c, t in cols.items()})
