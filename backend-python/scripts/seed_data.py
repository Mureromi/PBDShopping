from __future__ import annotations

import asyncio
import html
import random
from decimal import Decimal
from pathlib import Path

from sqlalchemy import delete, func, select, text

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine
from app.core.money import to_decimal, yuan_to_cents
from app.core.security import hash_password
from app.models.entities import (
    Admin,
    Customer,
    Inventory,
    Merchant,
    MerchantProfile,
    PolicyChunk,
    Product,
    ProductCategory,
    ProductImage,
    ProductSku,
    ProductSpec,
    User,
    UserAddress,
    UserRole,
)
from app.modules.catalog.spec_utils import (
    build_spec_dimensions,
    canonical_spec_fingerprint,
    format_spec_combination,
    normalize_spec_combination,
)

SEED = 2026
STATIC_IMAGES_DIR = Path(__file__).resolve().parent.parent / "static" / "images"

# 9 legacy buyer categories from frontend/project/src/views/Buyer/ProductList.vue
# + 1 demo category 10990001 (保健品) for negation-constraint demos.
CATEGORIES: list[tuple[int, str, str, str, int]] = [
    (1005000, "居家", "茶具、保温杯、收纳与居家日用", "#E07A5F", 22),
    (1005002, "美食", "茶叶礼盒、地方零食与品质饮品", "#D4A373", 20),
    (1010000, "服饰", "基础穿搭、针织与通勤配件", "#457B9D", 18),
    (1011000, "母婴", "喂养器具、柔和护理与益智玩具", "#E5989B", 18),
    (1013001, "个护", "洗护清洁、口腔护理与日常保养", "#6D597A", 18),
    (1019000, "严选", "口碑好物、材质升级与送礼精选", "#2A9D8F", 20),
    (1043000, "数码", "音频配件、充电设备与桌面外设", "#3A86FF", 22),
    (109243029, "运动", "轻量户外、健身器材与运动补水", "#588157", 20),
    (19999999, "杂项", "办公文具、旅行好物与创意小物", "#6C757D", 20),
    (10990001, "保健品", "营养膳食补充剂与草本养护礼盒（演示类目）", "#2B9348", 22),
]

CATEGORY_TEMPLATES: dict[int, dict[str, list[str]]] = {
    1005000: {
        "names": ["陶瓷功夫茶具", "玻璃冷水壶", "不锈钢茶漏杯", "恒温烧水壶", "棉麻桌旗套装", "硅胶防漏焖茶杯", "便携旅行茶盘", "实木茶杯托盘"],
        "descs": ["居家泡茶实用款，釉面光滑易清洗", "防烫手柄设计，日常客厅待客适用", "食品级304不锈钢，茶水分离方便携带", "简约日式风格，提升桌面收纳质感"],
        "materials": ["高硼硅玻璃", "304不锈钢", "316不锈钢", "骨瓷", "天然竹木"],
    },
    1005002: {
        "names": ["安溪铁观音清香型", "西湖明前龙井礼罐", "云南古树普洱熟茶", "福鼎老白茶饼礼盒", "每日坚果混合装", "低糖黑芝麻丸", "桂花乌龙冷泡茶包", "即食银耳莲子羹"],
        "descs": ["产地直采烘焙，香气清幽回甘持久", "独立小袋铝箔包装，防潮便携适合差旅", "礼盒装大气体面，适合日常待客与送礼", "配料表干净，无额外蔗糖添加"],
        "materials": ["茶叶礼罐", "食品铝箔袋", "礼盒纸箱", "玻璃瓶装"],
    },
    1010000: {
        "names": ["纯棉重磅圆领T恤", "羊毛混纺针织开衫", "防风轻薄冲锋衣", "速干运动短裤", "羊绒感保暖围巾", "真皮针扣腰带", "透气网面休闲鞋", "防泼水通勤双肩包"],
        "descs": ["亲肤透气面料，四季通勤百搭剪裁", "挺括版型不易起球，日常机洗打理方便", "多隔层收纳设计，轻松装下水杯与平板", "细腻缝线工艺，送礼自用均适宜"],
        "materials": ["精梳棉", "羊毛混纺", "聚酯纤维", "头层牛皮"],
    },
    1011000: {
        "names": ["PPSU宽口径奶瓶", "纯棉六层纱布浴巾", "食品级硅胶围兜", "恒温调奶器", "婴幼儿温和洗发沐浴露", "木质积木拼装盒", "防摔吸盘餐碗", "便携湿巾加热器"],
        "descs": ["不含双酚A材质，耐高温易消毒", "柔软亲肤无荧光剂，宝宝日常放心使用", "防滑稳固底座，减少用餐打翻烦恼", "温和无泪配方，泡沫易冲洗"],
        "materials": ["PPSU", "新疆棉", "液态硅胶", "榉木"],
    },
    1013001: {
        "names": ["声波电动牙刷", "氨基酸温和洁面乳", "植物精油护手霜", "无硅油控油洗发水", "便携漱口水条装", "舒缓保湿身体乳", "电动鼻毛修剪器", "负离子折叠吹风机"],
        "descs": ["低噪轻柔震动，多档清洁模式可调节", "滋润不黏腻，换季干燥护理优选", "便携旅行装尺寸，出差登机轻松收纳", "清淡草本香气，全家日常洗护适用"],
        "materials": ["ABS+硅胶", "植物萃取", "氨基酸表活"],
    },
    1019000: {
        "names": ["严选头层皮卡包", "双层抽真空咖啡罐", "进口榉木案板", "长绒棉四件套", "手工锤纹雪平锅", "静音桌面空气循环扇", "真丝眼罩礼盒", "复古黄铜镇纸"],
        "descs": ["甄选口碑工厂直供，细节打磨经久耐用", "极简礼盒包装，节日心意馈赠优选", "通过多项日常耐用检测，品质稳定可靠", "质感细腻配色克制，融入现代居家空间"],
        "materials": ["新疆长绒棉", "桑蚕丝", "黄铜", "头层牛皮"],
    },
    1043000: {
        "names": ["降噪蓝牙耳机Pro", "65W氮化镓快充头", "磁吸无线充电宝", "机械键盘87键茶轴", "双模静音无线鼠标", "Type-C扩展坞6合1", "铝合金笔记本支架", "便携蓝牙音箱Mini"],
        "descs": ["稳定低延迟连接，长续航满足全天办公", "折叠插脚小巧轻便，差旅通勤减负利器", "多口智能分流充电，过压过温双重保护", "人体工学弧度设计，久用不易疲劳"],
        "materials": ["阳极氧化铝", "阻燃PC", "ABS"],
    },
    109243029: {
        "names": ["TPE加厚防滑瑜伽垫", "可调节哑铃对装", "碳素减震登山杖", "运动防漏摇摇杯", "透气护膝运动护具", "计数无绳跳绳", "速干吸汗运动毛巾", "户外轻量折叠水袋"],
        "descs": ["高回弹防滑纹路，室内训练减震护膝", "轻量便携不占空间，通勤包侧袋轻松收纳", "人体工学防滑握把，长时间运动更稳固", "快干透气面料，洗后迅速恢复清爽"],
        "materials": ["TPE环保材质", "铝合金", "Tritan材质"],
    },
    19999999: {
        "names": ["皮面A5活页笔记本", "金属按动中性笔套装", "行李箱便携电子秤", "折叠晴雨两用伞", "多功能证件收纳包", "磁吸冰箱贴留言板", "旅行洗漱分装瓶", "桌面木质理线盒"],
        "descs": ["实用日常小物，细节贴心收纳有序", "小巧轻便易随身携带，居家办公都方便", "防泼水耐磨外层，应对日常通勤场景", "简约中性外观，送同学朋友都很实用"],
        "materials": ["道林纸", "不锈钢", "牛津布", "胡桃木"],
    },
    10990001: {
        "names": ["维生素D3软胶囊", "辅酶Q10营养胶囊", "氨糖软骨素钙片", "益生菌冻干粉礼盒", "叶黄素酯压片糖果", "复合B族维生素片", "蛋白粉营养罐装", "黑枸杞花青素饮"],
        "descs": ["日常膳食营养补充，按建议量温水送服", "本品为保健食品，不能替代药物治疗", "礼盒密封保存，置阴凉干燥处避光存放", "独立瓶装防潮设计，长辈日常保养参考"],
        "materials": ["铝塑瓶装", "独立条装", "礼盒包装"],
    },
}

# Curated anchor items with fixed IDs for deterministic M1/M2/M3 demos and boundary tests.
CURATED_PRODUCTS: list[dict] = [
    {
        "product_id": 101,
        "category_id": 1005000,
        "merchant_id": 1,
        "name": "便携茶水分离杯 350mL",
        "desc": "316不锈钢内胆，独立茶滤仓与防漏硅胶杯盖，杯身纤细可轻松放进通勤背包，适合高铁办公泡茶。",
        "price": Decimal("129.00"),
        "available": 25,
        "has_image": True,
        "specs": [
            ("容量", "350 mL", True, "商品铭牌"),
            ("材质", "316不锈钢", True, "质检报告"),
            ("保温时长", "6小时（室温20℃，95℃热水≥55℃）", True, "实验室测温记录"),
            ("尺寸", "68×205mm（可放通勤背包）", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 102,
        "category_id": 1005000,
        "merchant_id": 1,
        "name": "竹木公道杯 300mL",
        "desc": "简约手工玻璃茶具配防烫竹木套，无图演示样本。",
        "price": Decimal("68.50"),
        "available": 15,
        "has_image": False,
        "specs": [
            ("容量", "300 mL", True, "商品资料卡"),
            ("材质", "高硼硅玻璃+竹木", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 103,
        "category_id": 1005000,
        "merchant_id": 1,
        "name": "轻量焖茶壶 500mL",
        "desc": "双层真空结构搭配高硼硅防漏硅胶圈，外出携带滴水不漏（演示：零库存且仅描述含“防漏硅胶圈”）。",
        "price": Decimal("189.00"),
        "available": 0,
        "has_image": True,
        "specs": [
            ("容量", "500 mL", True, "商品资料卡"),
            ("材质", "304不锈钢+高硼硅玻璃", True, "商品资料卡"),
            ("保温时长", "8小时", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 104,
        "category_id": 1005000,
        "merchant_id": 1,
        "name": "曜石黑真空保温杯 420mL",
        "desc": "哑光磨砂杯身，带隐藏茶隔，适合装入双肩背包；保温实测时长资料暂未标注。",
        "price": Decimal("200.00"),
        "available": 12,
        "has_image": True,
        "specs": [
            ("容量", "420 mL", True, "商品资料卡"),
            ("尺寸", "70×215mm（可放通勤背包）", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 105,
        "category_id": 1005000,
        "merchant_id": 2,
        "name": "手工紫砂旅行茶具套装",
        "desc": "一壶三杯便携收纳包，价格边界测试样本（200.01元）。",
        "price": Decimal("200.01"),
        "available": 8,
        "has_image": True,
        "specs": [
            ("材质", "紫砂", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 201,
        "category_id": 10990001,
        "merchant_id": 2,
        "name": "草本茶多酚营养胶囊礼盒",
        "desc": "面向爱喝茶的长辈日常养护膳食补充剂，礼盒包装，含独立防潮铝箔板。",
        "price": Decimal("158.00"),
        "available": 30,
        "has_image": True,
        "specs": [
            ("剂型", "胶囊", True, "包装标签"),
            ("规格", "60粒/盒", True, "包装标签"),
        ],
    },
    {
        "product_id": 202,
        "category_id": 10990001,
        "merchant_id": 2,
        "name": "深海鱼油软胶囊 120粒",
        "desc": "高纯度DHA与EPA复合配方，无图片占位演示样本。",
        "price": Decimal("188.00"),
        "available": 20,
        "has_image": False,
        "specs": [
            ("规格", "120粒/瓶", True, "包装标签"),
            ("成分标注", "DHA+EPA", True, "包装标签"),
        ],
    },
    {
        "product_id": 203,
        "category_id": 10990001,
        "merchant_id": 2,
        "name": "西洋参枸杞元气礼盒",
        "desc": "草本营养礼盒，逢年过节长辈滋补选择（演示：零库存）。",
        "price": Decimal("199.00"),
        "available": 0,
        "has_image": True,
        "specs": [
            ("净含量", "180g/盒", True, "包装标签"),
        ],
    },
    {
        "product_id": 301,
        "category_id": 1005002,
        "merchant_id": 1,
        "name": "武夷山正山小种红茶礼盒 250g",
        "desc": "松烟蜜香传统工艺，防潮铝罐礼盒，送爱喝茶长辈的品质茶礼。",
        "price": Decimal("168.00"),
        "available": 40,
        "has_image": True,
        "specs": [
            ("净含量", "250g", True, "包装标签"),
            ("包装", "双罐礼盒装", True, "商品资料卡"),
        ],
    },
    {
        "product_id": 302,
        "category_id": 1005002,
        "merchant_id": 1,
        "name": "苏州碧螺春明前新茶 120g",
        "desc": "清香鲜爽，小袋分装便于携带与冲泡。",
        "price": Decimal("196.00"),
        "available": 18,
        "has_image": True,
        "specs": [
            ("净含量", "120g", True, "包装标签"),
        ],
    },
    {
        "product_id": 401,
        "category_id": 1043000,
        "merchant_id": 3,
        "name": "旗舰降噪耳机 X900",
        "desc": "主动降噪48dB，双设备切换，续航36小时。",
        "price": Decimal("899.90"),
        "available": 14,
        "has_image": True,
        "specs": [
            ("续航", "36小时", True, "商品资料卡"),
            ("接口", "USB-C", True, "商品资料卡"),
        ],
    },
]


def _render_product_svg(product_id: int, cat_name: str, product_name: str, color: str) -> str:
    safe_cat = html.escape(cat_name)
    short_title = html.escape(product_name[:12])
    second_line = html.escape(product_name[12:24]) if len(product_name) > 12 else ""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  <defs>
    <linearGradient id="bg-{product_id}" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{color}" stop-opacity="0.16"/>
      <stop offset="100%" stop-color="{color}" stop-opacity="0.34"/>
    </linearGradient>
  </defs>
  <rect width="480" height="360" fill="url(#bg-{product_id})" rx="16"/>
  <circle cx="385" cy="76" r="54" fill="{color}" fill-opacity="0.16"/>
  <circle cx="96" cy="292" r="72" fill="{color}" fill-opacity="0.12"/>
  <rect x="32" y="28" width="96" height="32" rx="16" fill="{color}"/>
  <text x="80" y="49" font-family="sans-serif" font-size="14" font-weight="600" fill="#ffffff" text-anchor="middle">{safe_cat}</text>
  <rect x="165" y="92" width="150" height="122" rx="22" fill="#ffffff" fill-opacity="0.92" stroke="{color}" stroke-width="2" stroke-opacity="0.35"/>
  <circle cx="240" cy="144" r="28" fill="{color}" fill-opacity="0.2"/>
  <rect x="206" y="182" width="68" height="10" rx="5" fill="{color}" fill-opacity="0.4"/>
  <text x="240" y="262" font-family="sans-serif" font-size="22" font-weight="700" fill="#1f2937" text-anchor="middle">{short_title}</text>
  <text x="240" y="294" font-family="sans-serif" font-size="19" font-weight="600" fill="#374151" text-anchor="middle">{second_line}</text>
  <text x="240" y="334" font-family="sans-serif" font-size="12" fill="#6b7280" text-anchor="middle">演示合成图 · ID #{product_id}</text>
</svg>
"""


def _write_svg_image(product_id: int, cat_name: str, product_name: str, color: str) -> str:
    STATIC_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"product_{product_id}.svg"
    path = STATIC_IMAGES_DIR / filename
    content = _render_product_svg(product_id, cat_name, product_name, color)
    path.write_text(content, encoding="utf-8")
    return f"/static/images/{filename}"


def build_synthetic_products() -> list[dict]:
    rng = random.Random(SEED)
    items: list[dict] = list(CURATED_PRODUCTS)
    per_cat_existing: dict[int, int] = {}
    for item in items:
        cid = item["category_id"]
        per_cat_existing[cid] = per_cat_existing.get(cid, 0) + 1

    next_id = 1001
    for cat_id, cat_name, _desc, _color, target_count in CATEGORIES:
        existing = per_cat_existing.get(cat_id, 0)
        to_create = target_count - existing
        tmpl = CATEGORY_TEMPLATES[cat_id]
        for idx in range(to_create):
            base_name = tmpl["names"][idx % len(tmpl["names"])]
            tier = ["经典款", "升级款", "便携版", "礼盒装", "居家版", "精选款"][idx % 6]
            code = f"S{cat_id % 100:02d}{idx + 1:02d}"
            name = f"{base_name} {tier} {code}"
            base_desc = tmpl["descs"][(idx + rng.randint(0, 2)) % len(tmpl["descs"])]
            desc = f"{base_desc}（合成演示商品，编号{code}，分类：{cat_name}）。"

            # Deterministic pricing with explicit .00 / .50 / .90 / .99 fractions
            whole = rng.randint(29, 399) if cat_id != 1043000 else rng.randint(59, 1299)
            cents = rng.choice([Decimal("0.00"), Decimal("0.50"), Decimal("0.90"), Decimal("0.99")])
            price = to_decimal(Decimal(whole) + cents)

            # ~10% zero stock, ~15% missing images
            available = 0 if (next_id % 10 == 0) else rng.randint(3, 60)
            has_image = (next_id % 7 != 0)

            material = tmpl["materials"][idx % len(tmpl["materials"])]
            specs = [("材质/包装", material, True, "合成资料卡")]
            if cat_id in (1005000, 109243029):
                specs.append(("容量/尺寸", rng.choice(["300 mL", "350 mL", "450 mL", "标准便携尺寸"]), True, "合成资料卡"))
            elif cat_id == 10990001:
                specs.append(("规格", rng.choice(["60粒/瓶", "90粒/盒", "120粒/瓶"]), True, "合成包装标签"))

            merchant_id = (idx % 3) + 1
            items.append(
                {
                    "product_id": next_id,
                    "category_id": cat_id,
                    "merchant_id": merchant_id,
                    "name": name,
                    "desc": desc,
                    "price": price,
                    "available": available,
                    "has_image": has_image,
                    "specs": specs,
                }
            )
            next_id += 1

    assert len(items) == 200, f"Expected 200 synthetic products, got {len(items)}"
    return items


async def seed_all() -> dict[str, int]:
    settings = get_settings()
    init_db_engine(settings.database_url, settings.db_echo)
    try:
        return await _seed_with_existing_engine()
    finally:
        await dispose_engine()


DEMO_POLICY_CHUNKS: list[dict[str, str]] = [
    {
        "chunk_id": "demo_policy_return_7d",
        "title": "[演示政策] 七天无理由退货说明",
        "scope": "after_sales_demo",
        "version": "2026.1-demo",
        "content": (
            "【演示政策，非真实商业承诺】本地演示商城支持签收后 7 天内申请未拆封、不影响二次销售的常规商品退货。"
            "茶饮食品类若已开封或防伪封条破损，演示规则默认不支持无理由退货；质量问题需凭订单记录联系售后核验。"
        ),
    },
    {
        "chunk_id": "demo_policy_shipping",
        "title": "[演示政策] 发货与物流说明",
        "scope": "shipping_demo",
        "version": "2026.1-demo",
        "content": (
            "【演示政策，非真实商业承诺】演示商城常规现货商品通常在下单后 24–48 小时内模拟发货，"
            "不含节假日与偏远地区特殊延迟；实际配送时效以具体商品和订单物流状态为准，本演示不承诺次日达或指定时刻送达。"
        ),
    },
    {
        "chunk_id": "demo_policy_warranty",
        "title": "[演示政策] 售后保修与换货说明",
        "scope": "warranty_demo",
        "version": "2026.1-demo",
        "content": (
            "【演示政策，非真实商业承诺】数码配件与小家电类演示商品如存在非人为功能故障，"
            "可发起换货或检测申请；具体质保期限若商品参数未标注，以厂商说明为准，AI 导购不得自行承诺年限。"
        ),
    },
    {
        "chunk_id": "demo_policy_health_notice",
        "title": "[演示政策] 保健品与营养补充剂提示",
        "scope": "compliance_demo",
        "version": "2026.1-demo",
        "content": (
            "【演示政策，非真实商业承诺】保健品类商品仅作日常膳食营养参考，不能替代药物治疗。"
            "特殊人群、孕妇或正在服药者请遵循商品标签或专业医师建议，导购不提供医疗诊断或疗效保证。"
        ),
    },
]


async def seed_policies_if_empty() -> int:
    """Idempotently ensure demo policy chunks exist without touching existing products/users."""
    session_factory = get_session_factory()
    inserted = 0
    async with session_factory() as db, db.begin():
        for chunk in DEMO_POLICY_CHUNKS:
            existing = await db.get(PolicyChunk, chunk["chunk_id"])
            if existing is None:
                db.add(
                    PolicyChunk(
                        chunk_id=chunk["chunk_id"],
                        title=chunk["title"],
                        scope=chunk["scope"],
                        version=chunk["version"],
                        content=chunk["content"],
                    )
                )
                inserted += 1
    return inserted


async def seed_if_empty() -> dict[str, int] | None:
    """Seed demo data only when the product table is empty (never overwrites user edits on restart)."""
    session_factory = get_session_factory()
    async with session_factory() as db:
        existing_count = int((await db.execute(select(func.count(Product.product_id)))).scalar_one())
    if existing_count > 0:
        return None
    result = await _seed_with_existing_engine()
    await seed_policies_if_empty()
    return result


async def _seed_with_existing_engine() -> dict[str, int]:
    session_factory = get_session_factory()
    cat_map = {cid: (name, color) for cid, name, _d, color, _n in CATEGORIES}
    products_data = build_synthetic_products()

    async with session_factory() as db, db.begin():
        if await db.get(Admin, 1) is None:
            db.add(Admin(admin_id=1, admin_name="demo_admin", password=hash_password("DemoAdmin#2026")))

        for mid, mname, maddr in [
            (1, "拼宝东自营茶居馆", "合成地址A区1号"),
            (2, "严选健康与好物店", "合成地址B区2号"),
            (3, "数码与运动体验店", "合成地址C区3号"),
        ]:
            existing_m = await db.get(Merchant, mid)
            if existing_m is None:
                db.add(
                    Merchant(
                        merchant_id=mid,
                        merchant_name=mname,
                        merchant_address=maddr,
                        password=hash_password("DemoMerchant#2026"),
                    )
                )
            else:
                existing_m.merchant_name = mname

        for cid, cname in [(1, "demo_buyer"), (2, "demo_buyer_2")]:
            existing_c = await db.get(Customer, cid)
            if existing_c is None:
                db.add(
                    Customer(
                        customer_id=cid,
                        customer_name=cname,
                        password=hash_password("DemoBuyer#2026"),
                        money=yuan_to_cents(Decimal("5000.00")),
                        address="合成测试收货地址",
                    )
                )

        await db.flush()

        for cat_id, cat_name, cat_desc, _color, _count in CATEGORIES:
            existing_cat = await db.get(ProductCategory, cat_id)
            if existing_cat is None:
                db.add(
                    ProductCategory(
                        category_id=cat_id,
                        category_name=cat_name,
                        description=cat_desc,
                    )
                )
            else:
                existing_cat.category_name = cat_name
                existing_cat.description = cat_desc

        await db.flush()

        for item in products_data:
            pid = item["product_id"]
            price_cents = yuan_to_cents(item["price"])
            existing_p = await db.get(Product, pid)
            if existing_p is None:
                db.add(
                    Product(
                        product_id=pid,
                        category_id=item["category_id"],
                        merchant_id=item["merchant_id"],
                        product_name=item["name"],
                        description=item["desc"],
                        price=price_cents,
                        is_active=True,
                        version=1,
                    )
                )
            else:
                existing_p.category_id = item["category_id"]
                existing_p.merchant_id = item["merchant_id"]
                existing_p.product_name = item["name"]
                existing_p.description = item["desc"]
                existing_p.price = price_cents
                existing_p.is_active = True

            existing_inv = await db.get(Inventory, pid)
            if existing_inv is None:
                db.add(Inventory(product_id=pid, available=item["available"], reserved=0))
            else:
                existing_inv.available = item["available"]
                existing_inv.reserved = 0

            await db.flush()

            await db.execute(delete(ProductImage).where(ProductImage.product_id == pid))
            if item["has_image"]:
                cat_name, color = cat_map[item["category_id"]]
                img_url = _write_svg_image(pid, cat_name, item["name"], color)
                db.add(ProductImage(product_id=pid, image=img_url))

            await db.execute(delete(ProductSpec).where(ProductSpec.product_id == pid))
            for k, v, verified, note in item["specs"]:
                db.add(
                    ProductSpec(
                        product_id=pid,
                        spec_key=k,
                        spec_value=v,
                        verified=verified,
                        source_note=note,
                    )
                )

        if db.get_bind().dialect.name == "postgresql":
            await _sync_postgres_sequences(db)

    await sync_p12_v2_data_if_needed()

    async with session_factory() as db:
        counts = {
            "categories": int((await db.execute(select(func.count(ProductCategory.category_id)))).scalar_one()),
            "products": int((await db.execute(select(func.count(Product.product_id)))).scalar_one()),
            "inventory": int((await db.execute(select(func.count(Inventory.product_id)))).scalar_one()),
            "zero_stock_products": int(
                (await db.execute(select(func.count(Inventory.product_id)).where(Inventory.available == 0))).scalar_one()
            ),
            "images": int((await db.execute(select(func.count(ProductImage.product_image_id)))).scalar_one()),
            "specs": int((await db.execute(select(func.count(ProductSpec.spec_id)))).scalar_one()),
            "merchants": int((await db.execute(select(func.count(Merchant.merchant_id)))).scalar_one()),
            "customers": int((await db.execute(select(func.count(Customer.customer_id)))).scalar_one()),
            "users": int((await db.execute(select(func.count(User.user_id)))).scalar_one()),
            "skus": int((await db.execute(select(func.count(ProductSku.sku_id)))).scalar_one()),
        }
        counts["missing_image_products"] = counts["products"] - counts["images"]

    return counts


# Curated multi-SKU variants (SUM(sku.available) strictly equals inventory.available;
# default SKU price_cents strictly equals product.Price).
CURATED_MULTI_SKUS: dict[int, list[dict]] = {
    101: [
        {"code": "SKU-000101-BLK-350", "spec": {"颜色": "曜石黑", "容量": "350mL"}, "price_cents": 12900, "available": 10, "is_default": True},
        {"code": "SKU-000101-WHT-350", "spec": {"颜色": "霜雪白", "容量": "350mL"}, "price_cents": 12900, "available": 10, "is_default": False},
        {"code": "SKU-000101-BLK-500", "spec": {"颜色": "曜石黑", "容量": "500mL"}, "price_cents": 14900, "available": 5, "is_default": False},
    ],
    104: [
        {"code": "SKU-000104-BLK-420", "spec": {"颜色": "曜石黑", "容量": "420mL"}, "price_cents": 20000, "available": 7, "is_default": True},
        {"code": "SKU-000104-SLV-420", "spec": {"颜色": "雾灰银", "容量": "420mL"}, "price_cents": 20000, "available": 5, "is_default": False},
    ],
    105: [
        {"code": "SKU-000105-STD", "spec": {"规格": "一壶三杯标准装", "礼盒": "便携布包"}, "price_cents": 20001, "available": 5, "is_default": True},
        {"code": "SKU-000105-GIFT", "spec": {"规格": "一壶四杯礼盒装", "礼盒": "礼盒装"}, "price_cents": 23900, "available": 3, "is_default": False},
    ],
    301: [
        {"code": "SKU-000301-250G", "spec": {"净含量": "250g", "包装": "双罐礼盒装"}, "price_cents": 16800, "available": 25, "is_default": True},
        {"code": "SKU-000301-500G", "spec": {"净含量": "500g", "包装": "尊享大礼盒"}, "price_cents": 29800, "available": 15, "is_default": False},
    ],
    401: [
        {"code": "SKU-000401-GRY", "spec": {"颜色": "深空灰", "版本": "标准降噪版"}, "price_cents": 89990, "available": 8, "is_default": True},
        {"code": "SKU-000401-WHT", "spec": {"颜色": "云母白", "版本": "标准降噪版"}, "price_cents": 89990, "available": 6, "is_default": False},
    ],
}

DEMO_MERCHANT_META: dict[int, dict[str, str]] = {
    1: {
        "slug": "pbd-tea-living",
        "desc": "拼宝东自营茶具、保温杯与东方生活好物旗舰店。",
        "phone": "400-800-0101",
    },
    2: {
        "slug": "pbd-selected-wellness",
        "desc": "严选居家日用、营养保健与送礼精选合作店铺。",
        "phone": "400-800-0102",
    },
    3: {
        "slug": "pbd-digital-sport",
        "desc": "数码音频外设、快充配件与轻量户外运动体验店。",
        "phone": "400-800-0103",
    },
}


async def sync_p12_v2_data_if_needed() -> dict[str, int]:
    """Idempotently sync unified users/roles/addresses/merchant_profiles and curated SPU/SKU data.

    Safe to call on both brand-new databases and P1.1 databases upgraded to P1.2.
    Never overwrites existing user addresses or custom merchant/SKU edits.
    """
    session_factory = get_session_factory()
    stats = {"users_created": 0, "addresses_created": 0, "skus_created": 0, "spus_updated": 0}
    async with session_factory() as db, db.begin():
        # 1. Ensure unified users + roles for legacy customers, merchants, admins
        async def _ensure_user_for(
            *,
            username: str,
            password_hash: str,
            display_name: str,
            role_code: str,
            phone: str | None = None,
            avatar_url: str | None = None,
            legacy_customer_id: int | None = None,
            legacy_merchant_id: int | None = None,
            legacy_admin_id: int | None = None,
        ) -> User:
            u: User | None = None
            if legacy_customer_id is not None:
                u = (
                    await db.execute(select(User).where(User.legacy_customer_id == legacy_customer_id))
                ).scalar_one_or_none()
            elif legacy_merchant_id is not None:
                u = (
                    await db.execute(select(User).where(User.legacy_merchant_id == legacy_merchant_id))
                ).scalar_one_or_none()
            elif legacy_admin_id is not None:
                u = (
                    await db.execute(select(User).where(User.legacy_admin_id == legacy_admin_id))
                ).scalar_one_or_none()
            if u is None:
                taken = (
                    await db.execute(select(User).where(User.username == username))
                ).scalar_one_or_none()
                safe_name = username if taken is None else f"{username}_{role_code}"
                u = User(
                    username=safe_name,
                    password_hash=password_hash,
                    display_name=display_name,
                    phone=phone,
                    avatar_url=avatar_url,
                    status="ACTIVE",
                    legacy_customer_id=legacy_customer_id,
                    legacy_merchant_id=legacy_merchant_id,
                    legacy_admin_id=legacy_admin_id,
                )
                db.add(u)
                await db.flush()
                stats["users_created"] += 1
            has_role = (
                await db.execute(
                    select(UserRole).where(UserRole.user_id == u.user_id, UserRole.role_code == role_code)
                )
            ).scalar_one_or_none()
            if has_role is None:
                db.add(UserRole(user_id=u.user_id, role_code=role_code))
                await db.flush()
            return u

        buyer_users: dict[int, User] = {}
        for cust in (await db.execute(select(Customer).order_by(Customer.customer_id.asc()))).scalars().all():
            u = await _ensure_user_for(
                username=cust.customer_name,
                password_hash=cust.password,
                display_name=cust.customer_name,
                role_code="customer",
                phone=cust.phone_number,
                avatar_url=cust.head_picture,
                legacy_customer_id=cust.customer_id,
            )
            buyer_users[int(cust.customer_id)] = u

        for merch in (await db.execute(select(Merchant).order_by(Merchant.merchant_id.asc()))).scalars().all():
            u = await _ensure_user_for(
                username=merch.merchant_name,
                password_hash=merch.password,
                display_name=merch.merchant_name,
                role_code="merchant",
                phone=merch.phone_number,
                avatar_url=merch.head_picture,
                legacy_merchant_id=merch.merchant_id,
            )
            mp = await db.get(MerchantProfile, merch.merchant_id)
            meta = DEMO_MERCHANT_META.get(int(merch.merchant_id), {})
            if mp is None:
                db.add(
                    MerchantProfile(
                        merchant_id=merch.merchant_id,
                        owner_user_id=u.user_id,
                        store_name=merch.merchant_name,
                        store_slug=meta.get("slug", f"merchant-{merch.merchant_id}"),
                        status="ACTIVE",
                        contact_phone=merch.phone_number or meta.get("phone"),
                        business_address=merch.merchant_address,
                        description=meta.get("desc", ""),
                        rating=Decimal("4.90"),
                    )
                )
            elif not mp.description and meta.get("desc"):
                mp.store_slug = meta.get("slug", mp.store_slug)
                mp.contact_phone = mp.contact_phone or meta.get("phone")
                mp.description = meta["desc"]

        for adm in (await db.execute(select(Admin).order_by(Admin.admin_id.asc()))).scalars().all():
            await _ensure_user_for(
                username=adm.admin_name,
                password_hash=adm.password,
                display_name=adm.admin_name,
                role_code="admin",
                legacy_admin_id=adm.admin_id,
            )

        await db.flush()

        # 2. Seed structured demo addresses only when a demo buyer has zero addresses
        demo_addr_specs: dict[int, list[dict]] = {
            1: [
                {
                    "recipient_name": "演示买家张三",
                    "phone": "13800138001",
                    "province": "上海市",
                    "city": "上海市",
                    "district": "浦东新区",
                    "detail_address": "世纪大道 100 号演示大厦 18 楼",
                    "postal_code": "200120",
                    "label": "公司",
                    "is_default": True,
                },
                {
                    "recipient_name": "演示买家张三",
                    "phone": "13800138001",
                    "province": "浙江省",
                    "city": "杭州市",
                    "district": "西湖区",
                    "detail_address": "文三路 88 号合成公寓 3 栋 501",
                    "postal_code": "310012",
                    "label": "家",
                    "is_default": False,
                },
            ],
            2: [
                {
                    "recipient_name": "演示买家李四",
                    "phone": "13800138002",
                    "province": "北京市",
                    "city": "北京市",
                    "district": "海淀区",
                    "detail_address": "中关村南大街 1 号测试园 B 座",
                    "postal_code": "100081",
                    "label": "默认",
                    "is_default": True,
                }
            ],
        }
        for cid, addr_list in demo_addr_specs.items():
            u = buyer_users.get(cid)
            if u is None:
                continue
            existing_addr_cnt = int(
                (await db.execute(select(func.count(UserAddress.address_id)).where(UserAddress.user_id == u.user_id))).scalar_one()
            )
            if existing_addr_cnt == 0:
                for addr in addr_list:
                    db.add(UserAddress(user_id=u.user_id, **addr))
                    stats["addresses_created"] += 1

        # 3. Ensure SPU metadata & SKU rows for every product (curated multi-SKU for anchor products)
        prods = list((await db.execute(select(Product).order_by(Product.product_id.asc()))).scalars().all())
        inv_map = {
            int(inv.product_id): inv
            for inv in (await db.execute(select(Inventory))).scalars().all()
        }
        for prod in prods:
            pid = int(prod.product_id)
            if not prod.spu_code:
                prod.spu_code = f"SPU-{pid:06d}"
                stats["spus_updated"] += 1
            if not prod.brand:
                prod.brand = "拼宝东严选" if prod.merchant_id == 1 else ("严选合作品牌" if prod.merchant_id == 2 else "极客优选")

            existing_skus = list(
                (await db.execute(select(ProductSku).where(ProductSku.product_id == pid).order_by(ProductSku.sku_id.asc()))).scalars().all()
            )
            inv = inv_map.get(pid)
            inv_avail = int(inv.available) if inv else 0
            inv_resv = int(inv.reserved) if inv else 0
            inv_sold = int(inv.sold) if inv else 0

            curated = CURATED_MULTI_SKUS.get(pid)
            if curated is not None:
                # Replace auto-backfilled single default SKU only if no real multi-SKU customization or order activity exists yet
                only_backfill_def = (
                    len(existing_skus) == 1
                    and existing_skus[0].sku_code == f"SKU-{pid:06d}-DEF"
                    and existing_skus[0].reserved == 0
                    and existing_skus[0].sold == 0
                    and inv_resv == 0
                    and inv_sold == 0
                    and inv_avail == sum(int(x["available"]) for x in curated)
                )
                if len(existing_skus) == 0 or only_backfill_def:
                    if only_backfill_def:
                        await db.execute(delete(ProductSku).where(ProductSku.sku_id == existing_skus[0].sku_id))
                        await db.flush()
                    for spec_def in curated:
                        norm_spec = normalize_spec_combination(spec_def["spec"])
                        fp = canonical_spec_fingerprint(norm_spec)
                        label = format_spec_combination(norm_spec)
                        db.add(
                            ProductSku(
                                product_id=pid,
                                sku_code=spec_def["code"],
                                sku_name=f"{prod.product_name}（{label}）"[:255],
                                spec_combination=norm_spec,
                                spec_fingerprint=fp,
                                price_cents=int(spec_def["price_cents"]),
                                available=int(spec_def["available"]),
                                reserved=0,
                                sold=0,
                                is_default=bool(spec_def["is_default"]),
                                is_active=bool(prod.is_active),
                                version=1,
                            )
                        )
                        stats["skus_created"] += 1
                    prod.spec_dimensions = build_spec_dimensions([x["spec"] for x in curated])
                    continue

            if len(existing_skus) == 0:
                norm_spec = normalize_spec_combination({"规格": "默认规格"})
                fp = canonical_spec_fingerprint(norm_spec)
                db.add(
                    ProductSku(
                        product_id=pid,
                        sku_code=f"SKU-{pid:06d}-DEF",
                        sku_name=f"{prod.product_name}（默认规格）"[:255],
                        spec_combination=norm_spec,
                        spec_fingerprint=fp,
                        price_cents=int(prod.price),
                        available=inv_avail,
                        reserved=inv_resv,
                        sold=inv_sold,
                        is_default=True,
                        is_active=bool(prod.is_active),
                        version=1,
                    )
                )
                prod.spec_dimensions = build_spec_dimensions([norm_spec])
                stats["skus_created"] += 1
            elif prod.spec_dimensions is None:
                prod.spec_dimensions = build_spec_dimensions([s.spec_combination for s in existing_skus])

        if db.get_bind().dialect.name == "postgresql":
            await _sync_postgres_sequences(db)

    return stats


_PG_SERIAL_TABLES: tuple[tuple[str, str], ...] = (
    ("admin", "AdminID"),
    ("merchant", "MerchantID"),
    ("customer", "CustomerID"),
    ("productcategory", "CategoryID"),
    ("product", "ProductID"),
    ("productimage", "ProductImageID"),
    ("product_spec", "spec_id"),
    ("users", "user_id"),
    ("user_roles", "id"),
    ("user_addresses", "address_id"),
    ("product_skus", "sku_id"),
)


async def _sync_postgres_sequences(db) -> None:
    """Synchronize PostgreSQL serial sequences after explicit-PK or backfill seeding."""
    for table_name, pk_col in _PG_SERIAL_TABLES:
        cnt = int((await db.execute(text(f'SELECT COUNT(*) FROM "{table_name}"'))).scalar_one())
        if cnt > 0:
            await db.execute(
                text(
                    f"SELECT setval("
                    f"pg_get_serial_sequence('{table_name}', '{pk_col}'), "
                    f'(SELECT MAX("{pk_col}") FROM "{table_name}"), '
                    f"true)"
                )
            )


if __name__ == "__main__":
    result = asyncio.run(seed_all())
    print("Seed completed (seed=2026):", result)
