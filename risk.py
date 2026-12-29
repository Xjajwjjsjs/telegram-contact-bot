"""Bounded, explainable spam scoring. No network, database, clock or model calls."""
from dataclasses import dataclass, field
import hashlib
import hmac
import re
import unicodedata

from vision import Scan

VERIFY, HOLD = 40, 75
WINDOW = 100
REASONS = {
    "placement": "广告位或获客推广", "directory": "搜索收录推广", "broadcast": "批量营销工具",
    "giveaway": "奖励或中奖诱导", "resale": "第三方服务推销",
    "gambling": "博彩或色情引流", "trade": "代收付或金融招揽", "recruit": "收益或招募宣传",
    "sales": "成组营销卖点", "invite": "引导点击或私联", "contact": "外部联系方式",
    "links": "外部链接", "hidden": "隐藏链接", "referral": "频道或邀请入口",
    "multiple": "多个引流目标", "forward": "转发式推广", "decorated": "密集表情或变体",
    "ocr": "图片内推广文字", "qr": "二维码", "split": "连续拆分发送",
    "same": "同人重复话术", "batch": "多人相似话术", "burst": "短时间密集投递",
    "repeat": "近期反复违规", "review_ad": "人工确认的同文广告", "review_ok": "人工纠正的同文",
    "support": "业务或售后语境", "reply": "已有双向交流", "report": "举报或核实信息",
    "checked": "近期已验证", "restricted": "限制期内", "manual": "管理员黑名单",
    "pending": "有待处理留言", "trusted": "管理员白名单", "edited": "待审原件已修改",
    "signup_bonus": "注册或开户的定额奖励", "intermediary": "引导联系指定人员",
    "settlement": "结算招揽与多个外部联系入口",
    "sequence": "跨账号重复拆发顺序", "destination": "重复引流入口", "channel": "频道或合作推广",
    "image_repeat": "重复海报", "routing": "待核对的外部入口",
}

# Normalize compatibility characters first. Only map confusables relevant to
# patterns below. Never translate the original message used for delivery.
_TRANSLATE = str.maketrans({
    "廣": "广", "吿": "告", "羣": "群", "發": "发", "聯": "联", "繫": "系",
    "賺": "赚", "錢": "钱", "體": "体", "優": "优", "會": "会", "點": "点",
    "擊": "击", "購": "购", "銷": "销", "業": "业", "頻": "频", "關": "关",
    "鍵": "键", "詞": "词", "機": "机", "組": "组", "錄": "录", "獲": "获",
    "營": "营", "費": "费", "碼": "码", "掃": "扫", "賭": "赌", "穩": "稳",
    "價": "价", "備": "备", "註": "注", "冊": "册", "頁": "页", "貼": "贴",
    "務": "务", "開": "开", "帶": "带", "螞": "蚂", "蟻": "蚁", "極": "极",
    "資": "资", "覽": "览", "導": "导", "鏈": "链", "禮": "礼", "隱": "隐",
    "詢": "询", "轉": "转", "а": "a", "е": "e", "о": "o", "ο": "o",
    "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ν": "v", "т": "t",
    "。": ".", "、": ".", "﹒": ".", "·": ".", "／": "/",
})
_VARIANTS = (
    (r"(?:广|guang)(?:诰|糕|槁|gao|告)|廣吿|广子", "广告"),
    (r"(?:薇|葳|微|威|wei)(?:芯|信|訫|心|鑫|xin)", "微信"),
    (r"(?:伽|迦|加)(?:微信|薇|微|威|vx|v信?|wechat)", "加微信"),
    (r"(?:裙|群|qun)(?:发|髮|法|fa)", "群发"),
    (r"(?:引|隐|yin)(?:硫|留|流|liu)", "引流"),
    (r"(?:私|丝|si)(?:聊|撩|liao)", "私聊"),
    (r"(?:联|连|聯|lian)(?:糸|系|係|xi)", "联系"),
)
_REMOVE = re.compile(r"[\W_]+", re.UNICODE)
_CONTACT = re.compile(r"(?<![a-z0-9_.+-])@[a-z0-9_]{3,32}|(?:\+?86[ -]?)?1[3-9]\d{9}(?!\d)|(?:vx|wechat|qq)\s*[:：]?\s*[a-z0-9_-]{5,30}", re.I)
_LINK = re.compile(r"(?:https?://|tg://|www\.|(?:t|telegram)\.me/|wa\.me/|"
                   r"(?<![a-z0-9])(?:[a-z0-9-]{1,48}\.){1,3}(?:com|net|org|vip|app|cc|top|xyz|io|me|cn|shop|club|pro|link|co|site)\b)"
                   r"[a-z0-9%+&?=/._-]{0,300}", re.I)
_CHAT = re.compile(r"(?:t(?:elegram)?\.me/|tg://|wa\.me/|discord\.gg/|[?&](?:start|ref|invite|aff)=)")
_OBFUSCATED = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]|(?:[\W_]{1,3}[\u4e00-\u9fff]){5,}")
_HANDLE = re.compile(r"(?<![0-9a-z_.+-])@\s*[a-z0-9_]{3,32}", re.I)
_OFFSITE = re.compile(r"(?:微信|加微|加v|vx|qq|wechat|飞机号|电报号)[a-z0-9]{5,28}")
_INTENT = re.compile(r"我(?:的|买|在|有|想|这|用|已经)|请问|怎么|怎么办|如何|哪个|哪里|可以吗|能否|能不能|"
                     r"打不开|不了|用不了|无法|不通|不行|不对|为什么|为啥|多少|出错|提示|失败|卡顿|报错|显示|没收到|"
                     r"退[款费]|没到[账帐]|不生效|帮忙|麻烦|恢复|支持吗|有问题|掉线|过期|重置|丢包|有点|有没有")
_BUSINESS = re.compile(r"niva|mio|套餐|节点|订阅|客户端|机场|网络|注册|登录|试用|邮箱|工单|续费|订单|定制|"
                       r"付款|充值|支付|折扣码|优惠码|邀请码|优惠券|流量|小火箭|clash|v2ray|singbox|anytls|"
                       r"余额|限速|退款|线路|直连|流媒体|延迟|服务器|路由|配置|专线|解锁|倍率|地区|速度|带宽|申诉|代理|客服|验证码")
_REPORT = re.compile(r"有人(?:冒充|骗|发)|是骗子吗|是不是诈骗|是不是你们|请核实|疑似诈骗|你们发的吗|举报|"
                     r"有人拿|冒充你|这是真的吗|收到(?:这|一条)|垃圾广告|被盗号|骗子冒充")
_PLACEMENT = ("投放广告", "广告投放", "广告位", "购买广告", "精准推广", "推广位", "精准获客", "代投放",
              "招商", "广告招商", "广告合作", "广告代理", "买广告", "置顶广告", "轮播广告", "精准引流",
              "关键词广告", "广告主", "出售广告", "接广告", "广告商", "关键词推广", "推广合作", "buyads", "promoteyourchannel")
_BROADCAST = ("群发", "代发", "群控", "批量私信", "自动私信", "引流", "刷粉", "涨粉", "增粉", "接码",
              "营销工具", "加群软件", "拉人进群", "粉丝增长", "自动加群", "流量主", "拉新", "代推广", "buyfollowers", "massdm", "bulkmessaging")
_SEARCH = ("蚂蚁搜索", "蚂蚁搜", "极搜", "搜群", "搜索引擎", "搜索机器人", "中文搜索", "电报导航", "导航机器人",
           "索引机器人", "频道收录", "免费收录", "收录群组", "搜索资源")
_GAMBLE = ("博彩", "投注", "下注", "网赌", "棋牌", "娱乐城", "真人娱乐", "赌博", "赌注", "赌场", "赌客", "赌盘",
           "包网", "百家乐", "足彩", "彩票", "体育竞猜", "盘口", "裸聊", "同城约", "约炮", "成人视频", "成人资源",
           "看片神器", "色情资源", "看片群", "成人频道", "吃瓜群", "onlinecasino", "sportsbetting")
_TRADE = ("代收", "代付", "跑分", "承兑", "洗钱", "能量租赁", "兑换trx", "高价收", "秒到账", "支付通道",
          "收款通道", "免签支付", "收u", "出u", "换u", "提币", "交易所", "币商", "币圈", "商户入驻")
_RECRUIT = ("兼职", "日结", "招募", "高薪", "招聘", "轻松赚", "躺赚", "日赚", "月入", "在家赚钱", "稳赚", "暴富",
            "网赚", "高回报", "无本", "返现", "投资理财", "被动收入", "日入", "日薪", "带你赚钱", "guaranteedprofit", "easyincome")
_REWARD = ("抽奖", "领红包", "中奖", "免费发放", "领取红包", "红包领取", "领取奖励", "免费领取", "空投",
           "领福利", "领取福利", "免费送", "送彩金", "赠送会员", "奖励领取", "送会员", "airdrop", "freegift", "giveaway")
_ACCELERATOR = ("加速器", "vpn", "机场")
_PITCH = ("官网", "点我", "稳定", "高速", "高速节点", "试试", "试用", "秒开", "专线", "免费", "全球", "折扣", "优惠",
          "长期", "加速", "畅享", "畅游", "不卡", "极速", "一键", "特价", "限时", "代理商")
_BUYER = re.compile(r"想(?:了解|咨询|购买|找)|怎么(?:投放|收费|合作)|价格多少|如何收费|接不接广告|请问.*(?:广告|推广)")
_OFFER = ("一对一", "下方", "全网", "免费", "低价", "优惠", "领取", "包月", "售后", "在线客服", "一手", "热销",
          "专属", "合作", "商务", "欢迎", "官方", "批发", "零售", "推广", "限时", "老板", "客户", "代理商", "老板们",
          "平台", "招募", "营销", "引流", "广告", "收录", "精准", "月活", "日活", "海量", "全天", "专享", "批量", "活动",
          "推荐码", "免手续费", "代发", "对接", "招商", "点击", "一键", "涨粉", "群发", "上线", "福利", "返利",
          "最低", "极速", "顶级", "专业", "畅享", "购买", "有意", "自助", "收益", "轮播", "置顶", "投放", "曝光",
          "加微信", "退订", "绑定", "专人", "全自动", "折扣", "渠道", "独家", "定制方案", "资源", "商家", "充值送",
          "特价", "买一送一", "免费送", "送彩金", "注册送", "充值有礼", "推广价", "接入商户", "红包", "招代理",
          "稳赚", "月入", "日结", "低至", "领福利", "开售", "免费发放", "bonus", "discount", "limitedoffer")
_CALL = ("找我", "联系", "私信", "私聊", "点击", "点我", "添加", "加微信", "加我", "加群", "进群", "关注", "领取",
         "扫码", "扫描", "咨询", "详询", "看主页", "个人简介", "看我签名", "直接下单", "立即", "退订", "加入",
         "快来", "购买链接", "访问官网", "点击下方", "入口", "了解更多", "一键直达", "收藏", "搜索关注", "领红包", "领福利", "clickhere", "contactus", "joinnow", "dmme", "buynow")
_DIRECT = ("加微信", "私聊", "私信我", "联系我", "联系商务", "加群", "进群", "加我", "扫码加入", "加好友",
           "点击领取", "点我领取", "领取福利", "扫描加入", "扫码领取", "关注频道", "立即加入")
_CHANNEL = ("群组", "频道", "群主", "老板", "机器人", "关键词", "收录", "商务", "排名", "曝光", "海量", "索引",
            "推广", "入口", "广告", "资源", "技术", "频道主", "轮播", "导航", "提交")
# Local to this rule so previously reviewed fingerprints stay valid.
_SETTLEMENT_CHARS = str.maketrans("結匯換墊現銀幣數資穩虛戶還嗎誰談擔兌", "结汇换垫现银币数资稳虚户还吗谁谈担兑")
_BILLING_QUERY = re.compile(r"还是|是否|找谁|联系谁|哪位|可信吗|是真的吗|[吗呢]$")
_SETTLEMENT = ("回款", "返佣", "结算", "通道费率", "代收", "代付", "换汇", "垫付", "下发", "返点", "出款")
_RAILS = ("usdt", "trc20", "erc20", "虚拟币", "稳定币", "数字货币", "承兑", "资金流水", "银行卡", "现金")
_DISTRIBUTION = ("频道", "招代理", "招商", "商户", "洽谈", "业务合作", "代理商", "商务", "供货", "加盟")
# A numeric incentive and an instruction to contact an intermediary must
# coincide. Registration, an amount, or a support contact alone is not a pitch.
_BONUS_CHARS = str.maketrans("戶贈獎勵員專經顧領諮還嗎這騙實誰絡負責兌換駐",
                             "户赠奖励员专经顾领咨还吗这骗实谁络负责兑换驻")
_SIGNUP_BONUS = re.compile(r"(?:注册|开户|开通|入驻|激活|新客|首充|首存|首次充值).{0,7}"
                           r"(?:赠|(?<![发传转])送|领|奖金|奖励|返(?!回)|得|获|享|补贴|红包|彩金).{0,5}"
                           r"(?:[0-9]{2,}|[0-9一二三四五六七八九十百千万]{1,6}(?:元|块|金|积分|点|天|美元|u|g|红包|彩金|体验金))")
_INTERMEDIARY = re.compile(r"(?:联系|联络|咨询|添加|私聊|私信|对接|详询|找).{0,5}"
                           r"(?:专员|专属客服|业务员|经理|主管|助理|负责人|顾问|专人)")
_BONUS_SUPPORT = re.compile(r"核实|真假|真的吗|是真的|是否|靠谱|被骗|诈骗|骗子|冒充|举报|骚扰|"
                            r"验证码|错误|异常|收不到|找不到|领取不了|无法领取|联系不上|"
                            r"(?:没|未)(?:有|能)?(?:收到|领到|领|送|返|拿到|到账|发放|兑现|生效)|不到账|"
                            r"发给我|这是|请教|想问|有疑问|找谁|联系谁|谁说|[吗呢嘛]$")
_TEMPLATE_LINK = re.compile(r"(?:[a-z0-9_./?%:@+=&-]{5,}|\d+)", re.I)


def clean(s):
    s = unicodedata.normalize("NFKC", s[:8192]).casefold().translate(_TRANSLATE)
    return "".join(c for c in s if unicodedata.category(c) not in ("Cf", "Mn", "Me", "Cs"))


def compact(s):
    value = _REMOVE.sub("", s)
    for pattern, replacement in _VARIANTS:
        value = re.sub(pattern, replacement, value)
    return value


def hits(value, words):
    return sum(word in value for word in words)


def digest(secret, scope, value):
    return hmac.new(secret, (scope + value).encode(), hashlib.sha256).hexdigest()[:32] if value else ""


@dataclass(frozen=True)
class Features:
    # Only the keyed fingerprints are eligible for persistence.
    exact: str
    template: str
    image: str
    destination: str
    distinct_handles: int
    body: str = field(repr=False)
    ocr: str = field(repr=False)
    links: int
    contacts: int
    hidden: int
    referral: bool
    decorated: bool
    forward: bool
    qr: bool
    media: bool
    short: bool
    scan: str
    question: bool = False


@dataclass(frozen=True)
class Context:
    trail: str = field(default="", repr=False)
    recent: int = 0
    duplicates: int = 0
    others: int = 0
    sequences: int = 0
    destinations: int = 0
    images: int = 0
    strikes: int = 0
    reviewed: str = ""
    replied: bool = False
    verified: bool = False


@dataclass(frozen=True)
class Decision:
    score: int
    reasons: tuple

    @property
    def action(self):
        return "hold" if self.score >= HOLD else "verify" if self.score >= VERIFY else "allow"


EMPTY_SCAN = Scan()


def extract(msg, secret, scan=EMPTY_SCAN):
    raw = msg.get("text") or msg.get("caption") or ""
    folded = clean(raw)
    image_text = clean(scan.text)
    body, ocr = compact(folded), compact(image_text)
    entities = msg.get("entities") or msg.get("caption_entities") or []
    hidden = [clean(e.get("url", "")[:500]) for e in entities if e.get("type") == "text_link"]
    types = [e.get("type") for e in entities]
    # Decode at most a handful of QR payloads as inert strings. Never fetch them.
    targets = [*hidden, *(clean(code[:1024]) for code in scan.codes[:4])]
    packed = re.sub(r"\s+", "", folded).replace("t点me/", "t.me/")
    packed = packed.replace("hxxps://", "https://").replace("[.]", ".")
    links = _LINK.findall(packed)
    image_links = _LINK.findall(image_text)
    nlinks = max(len(links), types.count("url")) + len(hidden) + int(bool(image_links))
    nlinks += sum(bool(_LINK.search(code)) and code not in image_links and code not in links
                  for code in targets[len(hidden):])
    ncontacts = max(len(_CONTACT.findall(folded)),
                    sum(t in ("mention", "text_mention", "phone_number", "email") for t in types))
    if _OFFSITE.search(body):
        ncontacts = max(1, ncontacts)
    ncontacts += int(bool(_HANDLE.search(image_text) or _OFFSITE.search(ocr)))
    referral = any(_CHAT.search(link) for link in [*links, *targets, *image_links]) or bool(
        re.search(r"@[a-z0-9_]{2,28}bot\b", folded))
    decorated = bool(_OBFUSCATED.search(raw)) or types.count("custom_emoji") >= 4 or sum(
        ord(c) >= 0x1f000 for c in raw) >= 7
    # Exact feedback includes the destinations (including hidden ones) and media.
    # A short generic greeting is never eligible to become an advertising rule.
    stable = folded.strip() + "\n" + "\n".join(targets)
    photo = msg.get("photo")
    item = photo[-1] if isinstance(photo, list) and photo else msg.get("document")
    fid = item.get("file_unique_id") if isinstance(item, dict) else ""
    if fid:
        stable += "\n" + fid
    exact = digest(secret, "exact:", stable) if len(body) >= 10 or targets or fid else ""
    template = compact(_TEMPLATE_LINK.sub(" ", folded))
    if len(template) < 8:
        template = body if len(body) >= 14 else ""
    # Match a promoted Telegram handle across link/mention variants and changing
    # referral parameters, without persisting the handle, URL or query string.
    handles = re.findall(r"(?:t(?:elegram)?\.me/|tg://resolve\?domain=|(?<![a-z0-9_.+-])@)([a-z0-9_]{4,32})",
                         " ".join([folded, *targets, *image_links]))
    destination = digest(secret, "destination:", handles[0]) if handles else ""
    shape = scan.shape if scan.shape and 9 <= int(scan.shape, 16).bit_count() <= 55 else ""
    return Features(exact, digest(secret, "pattern:", template), digest(secret, "shape:", shape), destination,
                    len(set(handles)), body, ocr, nlinks, ncontacts, len(hidden), referral, decorated, bool(msg.get("forward_origin")),
                    bool(scan.codes), bool(photo or item or scan.status != "none"), len(body) <= 60, scan.status,
                    folded.rstrip().endswith("?"))


def _topics(value):
    channels = hits(value, _CHANNEL)
    return {
        "placement": hits(value, _PLACEMENT) or ("广告" in value and "投放" in value),
        "broadcast": hits(value, _BROADCAST),
        "directory": hits(value, _SEARCH) or ("搜索" in value and channels >= 2)
                     or ("导航" in value and channels >= 2) or ("收录" in value and channels >= 2),
        "gambling": (hits(value, _GAMBLE) or ("赌" in value and ("网" in value or "钱" in value))
                     or ("娱乐" in value and "注册" in value and hits(value, ("送", "彩金", "红包", "上分")))
                     or (hits(value, ("新台", "新盘", "上分", "平台", "娱乐", "游戏")) and
                         hits(value, ("彩金", "包赢", "返水", "送彩", "送彩金", "提款", "下注")))),
        "trade": hits(value, _TRADE) or ("钱包" in value and ("机器人" in value or "兑换" in value)),
        "recruit": hits(value, _RECRUIT),
        "giveaway": hits(value, _REWARD),
        "resale": hits(value, _ACCELERATOR) and hits(value, _PITCH) >= 4,
    }


def _bonus_pitch(f, tail):
    """Do not attribute a complete earlier pitch to a later greeting."""
    current = (f.body + f.ocr).translate(_BONUS_CHARS)
    if not current or (f.question and re.search("niva|mio", current)):
        return False
    if not (_SIGNUP_BONUS.search(current) and _INTERMEDIARY.search(current)):
        if not tail or not f.short:
            return False
        previous = tail.translate(_BONUS_CHARS)
        if _SIGNUP_BONUS.search(previous) and _INTERMEDIARY.search(previous):
            return False
        current = previous + current
        if not (_SIGNUP_BONUS.search(current) and _INTERMEDIARY.search(current)):
            return False
    return not (_INTENT.search(current) or _REPORT.search(current) or _BUYER.search(current)
                or _BONUS_SUPPORT.search(current))


def evaluate(f, ctx=Context()):
    """Evaluate at arrival time. No later reply, block or label is visible here."""
    weights = {}

    def add(key, weight):
        if weight:
            weights[key] = weight

    value = f.body
    img = f.ocr
    own = _topics(value)
    tail = ctx.trail[-260:]
    together = compact(tail + value) if tail else value
    prior = _topics(tail) if tail else {}
    joined = _topics(together) if tail else own
    pictured = _topics(img) if img else {}
    offer = hits(value, _OFFER)
    target = f.links + f.contacts
    if tail and not target and re.search(r"(?:加微信|微信|qq|vx|电报号)[a-z0-9]{5,28}$", together):
        target = 1
    invite = hits(value, _CALL)
    media_ad = bool(img and (any(pictured.values()) or hits(img, _OFFER) >= 4
                    or (target and hits(img, _DIRECT))))
    if tail and not target and hits(tail, _CALL) and re.search(r"(?:tme|telegramme)[a-z0-9]{5,30}", together):
        target = 1
    fresh = bool(any(own.values()) or offer or invite or target or f.qr or media_ad)
    split = bool(tail and f.short and (
        any(joined[k] and not own[k] and not prior[k] for k in joined)
        or (any(joined.values()) and (fresh or (ctx.recent >= 1 and len(value) > 4)))
        or (target and hits(tail, _CALL)) or (hits(together, _CALL) and not hits(tail, _CALL) and not invite)))
    topics = {k for k in own if own[k] or (split and joined[k]) or pictured.get(k)}
    if split:
        offer = max(offer, hits(together, _OFFER))
        invite = max(invite, hits(together, _CALL))
    if media_ad:
        offer = max(offer, hits(img, _OFFER))
        invite = max(invite, hits(img, _CALL))
    pitch = bool(topics or offer >= 3 or (invite and target))
    strong = bool(len(topics) >= 2 or (topics and (offer >= 3 or target >= 2 or f.referral))
                  or (offer >= 5 and target))
    if _bonus_pitch(f, tail):
        add("signup_bonus", 38)
        add("intermediary", 14 if f.question else 32)
        invite = max(invite, 1)
        strong = pitch = True
    # Multiple addresses alone are common in support and abuse reports. A
    # payout offer additionally needs a payment rail and a distribution pitch.
    if f.distinct_handles >= 2 and target >= 2 and invite:
        terms = ((together if split else value) + img).translate(_SETTLEMENT_CHARS)
        query = _BUSINESS.search(value) and _BILLING_QUERY.search(value.translate(_SETTLEMENT_CHARS))
        if (hits(terms, _SETTLEMENT) and hits(terms, _RAILS) and hits(terms, _DISTRIBUTION)
                and not query and not _INTENT.search(value) and not _REPORT.search(value)):
            add("settlement", 30)
            strong = True
    for i, key in enumerate(sorted(topics)):
        add(key, (34 if key in ("gambling", "placement", "broadcast") else 29) if i == 0 else 14)
    if offer >= 2:
        add("sales", min(36, 5 * offer + (4 if offer >= 4 else 0)))
    if invite:
        add("invite", min(20, (12 if pitch or target else 5) + 4 * (invite - 1)))
    if f.contacts or target > f.links:
        add("contact", 17 if pitch else 10)
    if invite and target and (not f.links or f.referral):
        add("routing", 13)
    if target and ("加微信" in together or "加微信" in img):
        add("routing", 22)
    if "directory" in topics and (hits(together, _SEARCH) >= 2 or (target and hits(together, _CHANNEL) >= 2)):
        add("directory", 42)
    if "giveaway" in topics and target and invite:
        add("giveaway", 39)
    if "recruit" in topics and target and (hits(together, _RECRUIT) >= 2 or hits(img, _RECRUIT) >= 2):
        add("recruit", 43)
    if "gambling" in topics and (target or hits(together, ("送", "奖金", "返水", "提现"))):
        add("gambling", 47)
    if "broadcast" in topics and hits(together, ("找不到", "群发器", "获客", "群发工具")):
        add("broadcast", 43)
    if "broadcast" in topics and ("自动" in together or "机器人" in together or "软件" in together
                                  or (len(together) > 10 and "防封" in together)):
        add("broadcast", 48)
    if "trade" in topics and "官方" in together and f.contacts >= 2:
        add("trade", 42)
    if f.links:
        add("links", 13 if pitch else 6)
    if f.referral and target >= 2 and (hits(value, ("频道", "同城", "合作", "引流", "招募", "资源")) or
                                        (len(value) > 60 and f.contacts and not _INTENT.search(value))):
        add("channel", 18 if not pitch else 10)
    if ctx.destinations and (invite or f.referral or offer):
        add("destination", min(24, 10 + 5 * ctx.destinations))
    if f.hidden:
        add("hidden", 13 if pitch or f.referral else 6)
    if f.referral:
        add("referral", 12 if pitch else 9)
    if target >= 2:
        add("multiple", min(18, target * 5))
    if f.qr:
        add("qr", 16 if f.referral or pitch else 5)
    if media_ad:
        add("ocr", 16 if pictured.get("gambling") or pictured.get("recruit") else 10)
    if f.forward and (pitch or f.referral or target >= 2):
        add("forward", 10)
    if f.decorated and (pitch or target):
        add("decorated", 9)
    if split:
        add("split", 16)
    support = (bool(_BUSINESS.search(value)) and bool(_INTENT.search(value)))
    support |= bool(re.search("niva|mio", value) and _BUSINESS.search(value) and offer <= 3)
    support |= bool(img and _BUSINESS.search(img) and not media_ad and not pitch)
    support |= bool(tail and _BUSINESS.search(tail) and not strong)
    buyer = not target and not f.forward and not media_ad and bool(_BUYER.search(value))
    if buyer and not (topics - {"placement", "directory"}) and offer <= 5:
        add("support", min(-12, 22 - sum(weights.values())))
    elif support:
        add("support", -30 if not (strong or (split and topics) or (topics and ctx.recent and invite)) else -6)
    if _REPORT.search(value) and not ctx.duplicates and not ctx.strikes:
        cap = VERIFY + 5 if strong and (target > 1 or f.referral) else 25
        add("report", min(-12, cap - sum(weights.values())))
    if ctx.replied and not strong:
        add("reply", -15)
    if f.hidden and f.forward and f.decorated and invite and len(value) >= 50:
        add("routing", 20)
    if (fresh or split) and ctx.recent >= 2:
        add("burst", min(15, (ctx.recent - 1) * 5))
    if ctx.duplicates and (pitch or target or len(value) >= 18):
        add("same", min(30, 10 * ctx.duplicates))
    if ctx.others and (pitch or target or len(value) >= 12):
        add("batch", min(24, 12 + 4 * ctx.others))
    if (len(value) >= 20 and not support and not ctx.replied and not buyer and not _REPORT.search(value)
            and (ctx.others >= 2 or ctx.duplicates >= 2)):
        key = "batch" if ctx.others >= 2 else "same"
        add(key, max(weights.get(key, 0), VERIFY if not pitch and not target else 25))
    if (ctx.sequences and not ctx.replied and not buyer and not _REPORT.search(value)
            and not (support and _INTENT.search(value) and not f.contacts)):
        # A second account sent the same pair of substantial fragments in
        # the same order within seconds. This can prompt a check on its own.
        add("sequence", max(14, VERIFY + 4 - sum(weights.values())))
    if ctx.images and (pitch or target or f.qr):
        add("image_repeat", 12)
    if (not ctx.replied and not support and not pitch and f.referral and f.short
            and (f.qr or not value or re.fullmatch(r"(?:https?)?(?:tme|telegramme|tg)[a-z0-9]*", value))):
        add("routing", 26)
    if ctx.strikes and (pitch or target or split or f.qr):
        add("repeat", min(30, ctx.strikes * 12))
    score = sum(weights.values())
    if ctx.reviewed == "ad":
        add("review_ad", max(100, 100 - score))
    elif ctx.reviewed == "ok" and not ctx.strikes and ctx.duplicates < 2:
        add("review_ok", -max(score, 0))
    elif ctx.verified and score < HOLD and not strong and not ctx.strikes and not ctx.duplicates and not ctx.destinations and not ctx.sequences:
        add("checked", -10)
    return Decision(max(0, min(100, sum(weights.values()))), tuple(weights))
