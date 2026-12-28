"""Small, single-use inline challenges. The callback carries no answer index or visitor ID."""
from dataclasses import dataclass
import secrets

RANDOM = secrets.SystemRandom()
OBJECTS = ("苹果", "白云", "雨伞", "水杯", "月亮", "书本", "公交车", "大树", "太阳", "气球", "帽子", "草莓")
CATEGORIES = {
    "水果": ("苹果", "桃子", "橘子", "香蕉", "西瓜", "草莓"),
    "动物": ("小猫", "小狗", "老虎", "兔子", "鲸鱼", "海豚"),
    "交通工具": ("汽车", "单车", "飞机", "轮船", "地铁", "火车"),
    "颜色": ("红色", "黄色", "紫色", "绿色", "蓝色", "白色"),
}


@dataclass(frozen=True)
class Puzzle:
    question: str
    nonce: str
    options: tuple
    answer: str


def puzzle():
    variant = RANDOM.randrange(4)
    if variant == 0:
        a, b = RANDOM.randint(4, 13), RANDOM.randint(1, 4)
        op = RANDOM.choice(("+", "−"))
        correct = a + b if op == "+" else a - b
        choices = RANDOM.sample([i for i in range(max(0, correct - 5), correct + 6) if i != correct], 5)
        question = f"选出 {a} {op} {b} 的结果。"
    elif variant == 1:
        target = RANDOM.choice(tuple(CATEGORIES))
        correct = RANDOM.choice(CATEGORIES[target])
        choices = RANDOM.sample([x for k, v in CATEGORIES.items() if k != target for x in v], 5)
        question = f"哪一个是{target}？"
    elif variant == 2:
        values = RANDOM.sample(OBJECTS, 6)
        loc = RANDOM.randint(1, 4)
        direction = RANDOM.choice(("左", "右"))
        correct = values[loc - 1 if direction == "左" else loc + 1]
        question = "　".join(values) + f"\n「{values[loc]}」{direction}边紧挨着的是什么？"
        choices = [v for v in values if v != correct]
    else:
        values = RANDOM.sample(range(11, 80), 6)
        which = RANDOM.choice(("大", "小"))
        correct = max(values) if which == "大" else min(values)
        question = f"选出下面最{which}的数字。"
        choices = [v for v in values if v != correct]
    nonce = secrets.token_urlsafe(10)
    answer = secrets.token_urlsafe(9)
    options = [(str(x), secrets.token_urlsafe(9)) for x in choices] + [(str(correct), answer)]
    RANDOM.shuffle(options)
    return Puzzle(question, nonce, tuple(options), answer)
