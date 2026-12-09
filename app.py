import requests
from urllib.parse import urlparse
from flask import Flask, render_template, request, jsonify, redirect, url_for, Response, g
from api import JavClient
import config as cfg
import time
import threading
from requests.adapters import HTTPAdapter
from datetime import datetime
import logging
import struct
from api_docs import API_DOCS


app = Flask(__name__)
jav_client = JavClient()


""" ↓ 日志 """
logging.basicConfig(
    level=logging.WARNING,
    format='%(name)s: %(message)s',
)

# 屏蔽 werkzeug 自带的请求日志，避免与 access logger 重复
logging.getLogger('werkzeug').setLevel(logging.WARNING)

logger = logging.getLogger('access')
logger.setLevel(logging.INFO)

# 让 Waitress 的启动信息 / 运行信息可见，但不放行 urllib3、requests 的 INFO
logging.getLogger('waitress').setLevel(logging.INFO)

@app.before_request
def log_request_start():
    g.request_start_time = time.perf_counter()

@app.after_request
def log_request_end(response):
    start_time = getattr(g, 'request_start_time', None)
    elapsed = (time.perf_counter() - start_time) * 1000 if start_time else 0.0
    timestamp = datetime.now().strftime('%d/%b/%Y %H:%M:%S')
    logger.info(
        '%s - - [%s] "%s %s %s" %s - %.2f ms',
        request.remote_addr, timestamp,
        request.method, request.full_path.rstrip('?'),
        request.environ.get('SERVER_PROTOCOL', 'HTTP/1.1'),
        response.status_code, elapsed,
    )
    return response
""" ↑ 日志 """

""" ↓ 解密图片 """
# 限制单个 HTTP 请求体的最大大小为25MB
app.config['MAX_CONTENT_LENGTH'] = 25 * 1024 * 1024  # 25MB

# 限制同时下载的图片数
_download_semaphore = threading.BoundedSemaphore(100)

# 全局 Session 复用连接池
_session = requests.Session()
_session.trust_env = False
_session.mount("https://", HTTPAdapter(pool_connections=10, pool_maxsize=20))
_session.mount("http://", HTTPAdapter(pool_connections=10, pool_maxsize=20))
""" ↑ 解密图片 """


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/actor/<actor_id>')
def actor_page(actor_id):
    return render_template('actor_home.html', actor_id=actor_id)


@app.route('/movie/<movie_id>')
def movie_detail(movie_id):
    return render_template('movie_detail.html')


@app.route('/api/actor/<actor_id>', methods=['GET'])
def get_actor_info(actor_id):
    try:
        data = jav_client._get(
            f"/v1/actors/{actor_id}",
            params={"from_rankings": "false"}
        )
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/movies', methods=['GET'])
def get_movies():
    actor_id = request.args.get('actor_id')
    tags = request.args.get('tags', '')
    filter_tags = request.args.get('filter_tags', '')
    year = request.args.get('year', '')
    sort_by = request.args.get('sort_by', 'release')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1)
    limit = request.args.get('limit', 24)

    # 构造 filter_by: 0:a:演员ID:筛选标签:年份
    # 筛选标签字段即使为空也要保留占位
    filter_by = f"0:a:{actor_id}:{filter_tags}"
    if year:
        filter_by += f":{year}"

    params = {
        "filter_by": filter_by,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    if tags:
        params["filter_by_tags"] = tags

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/movie/<movie_id>', methods=['GET'])
def get_movie_detail(movie_id):
    try:
        data = jav_client._get(
            f"/v4/movies/{movie_id}",
            params={"from_rankings": "false"}
        )
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/movie/<movie_id>/magnets', methods=['GET'])
def get_movie_magnets(movie_id):
    """磁力链接接口（默认 v2，含 ED2K；可通过 ?v=1 回退到 v1）"""
    version = request.args.get('v', '2')
    try:
        if version == '1':
            data = jav_client._get(f"/v1/movies/{movie_id}/magnets")
        else:
            data = jav_client.get_movie_magnets_v2(movie_id)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/movie/<movie_id>/reviews', methods=['GET'])
def get_movie_reviews(movie_id):
    sort_by = request.args.get('sort_by', 'hotly')
    page = request.args.get('page', 1)
    limit = request.args.get('limit', 24)

    params = {
        "sort_by": sort_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get(f"/v1/movies/{movie_id}/reviews", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/tags')
def tags():
    return render_template('tags.html')

@app.route('/api/tags', methods=['GET'])
def get_tags():
    req_type = request.args.get('type', '0')
    try:
        data = jav_client._get("/v2/tags", params={"type": req_type})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/tags/movies', methods=['GET'])
def get_tags_movies():
    # 接收类别参数
    req_type = request.args.get('type', '0')
    base_tags = request.args.get('base_tags', '')
    other_tags = request.args.get('other_tags', '')
    duration_tags = request.args.get('duration_tags', '')
    year = request.args.get('year', '')
    month = request.args.get('month', '')
    sort_by = request.args.get('sort_by', 'release')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 动态使用 req_type 拼接 7 段式 filter_by: 类别:t:基本标签:其他标签:年份:时长标签:月份
    filter_by = f"{req_type}:t:{base_tags}:{other_tags}:{year}:{duration_tags}:{month}"

    params = {
        "filter_by": filter_by,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/actors/recommend', methods=['GET'])
def get_actors_recommend():
    try:
        data = jav_client._get("/v1/actors/recommend")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/search')
def search_page():
    keyword = request.args.get('q', '')
    return render_template('search.html', initial_keyword=keyword)


@app.route('/api/search', methods=['GET'])
def api_search_movies():
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({"success": 1, "data": {"movies": [], "actors": [], "current_page": 1}})

    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 接收目标类型：movie 或 actor
    search_type = request.args.get('type', 'movie')

    movie_type = request.args.get('movie_type', 'all')
    movie_sort_by = request.args.get('movie_sort_by', 'relevance')
    movie_filter_by = request.args.get('movie_filter_by', 'all')

    params = {
        "q": q,
        "from_recent": "false",
        "type": search_type,
        "movie_type": movie_type,
        "movie_sort_by": movie_sort_by,
        "movie_filter_by": movie_filter_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v2/search", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/hot')
def hot_page():
    return render_template('hot.html')

@app.route('/api/hot', methods=['GET'])
def api_get_hot_rankings():
    period = request.args.get('period', 'daily')
    filter_by = request.args.get('filter_by', 'all')
    try:
        data = jav_client.playback_rankings(period=period, filter_by=filter_by)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/top250')
def top250_page():
    """Top 250 页面"""
    return render_template('top250.html')

@app.route('/api/top250', methods=['GET'])
def api_get_top250():
    """Top 250 数据接口"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 50, type=int)
    req_type = request.args.get('type', 'all')
    type_value = request.args.get('type_value', '')

    try:
        data = jav_client.top250(page=page, limit=limit, req_type=req_type, type_value=type_value)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/latest')
def latest_page():
    """最新上架页面"""
    return render_template('latest.html')

@app.route('/api/latest', methods=['GET'])
def api_get_latest():
    """最新上架数据接口"""
    req_type = request.args.get('type', 'all')
    filter_by = request.args.get('filter_by', 'all')
    sort_by = request.args.get('sort_by', 'update')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "type": req_type,
        "filter_by": filter_by,
        "sort_by": sort_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/latest", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/rankings')
def rankings_page():
    """综合排行榜页面"""
    return render_template('rankings.html')

@app.route('/api/rankings', methods=['GET'])
def api_get_rankings():
    """多类别排行榜数据接口"""
    # 接收前端传来的参数
    period = request.args.get('period', 'daily')  # daily, weekly, monthly, actor_monthly
    req_type = request.args.get('type', '0')      # 0:有码, 1:无码, 2:欧美, 3:FC2

    try:
        if period == 'actor_monthly':
            # 演员月榜接口
            data = jav_client._get("/v1/rankings/actors", params={"type": req_type})
        else:
            # 作品榜单接口
            data = jav_client._get("/v1/rankings", params={"type": req_type, "period": period})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 番号系列相关路由 =================

@app.route('/code/<code_id>')
def code_page(code_id):
    """渲染番号详情主页"""
    return render_template('code_home.html', code_id=code_id)


@app.route('/api/code/<code_id>', methods=['GET'])
def api_get_code_info(code_id):
    """获取番号基础信息"""
    try:
        data = jav_client._get(f"/v1/codes/{code_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/code/movies', methods=['GET'])
def api_get_code_movies():
    """获取番号下的影片列表 (支持筛选和排序)"""
    code_id = request.args.get('code_id')
    if code_id:
        code_id = str(code_id).upper()
    filter_val = request.args.get('filter_by', '')  # p(可播放), m(磁链), c(字幕), 空(全部)
    sort_by = request.args.get('sort_by', 'digit')  # 默认按番号排序
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by 字段: 0:c:番号ID:过滤条件 (例如 0:c:MO:m)
    filter_str = f"0:c:{code_id}:{filter_val}"

    params = {
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 清单相关路由 =================

@app.route('/list/<list_id>')
def list_page(list_id):
    """清单详情页"""
    return render_template('list_home.html', list_id=list_id)


@app.route('/api/list/<list_id>', methods=['GET'])
def api_get_list_info(list_id):
    """获取清单基本信息"""
    try:
        data = jav_client._get(f"/v1/lists/{list_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/list/movies', methods=['GET'])
def api_get_list_movies():
    """获取清单下的影片列表（支持筛选和排序）"""
    list_id = request.args.get('list_id')
    if not list_id:
        return jsonify({"success": 0, "error": "缺少 list_id"}), 400

    filter_val = request.args.get('filter_by', '')   # p, m, c 或空
    sort_by = request.args.get('sort_by', 'update')  # update, release, score
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by: 0:l:list_id:filter
    filter_str = f"0:l:{list_id}:{filter_val}"
    params = {
        "type": 0,
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 系列相关路由 =================

@app.route('/series/<series_id>')
def series_page(series_id):
    """系列详情页"""
    return render_template('series_home.html', series_id=series_id)


@app.route('/api/series/<series_id>', methods=['GET'])
def api_get_series_info(series_id):
    """获取系列基本信息"""
    try:
        data = jav_client._get(f"/v1/series/{series_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/series/movies', methods=['GET'])
def api_get_series_movies():
    """获取系列下的影片列表 (支持筛选和排序)"""
    series_id = request.args.get('series_id')
    if not series_id:
        return jsonify({"success": 0, "error": "缺少 series_id"}), 400

    filter_val = request.args.get('filter_by', '')   # p(可播放), m(磁链), c(字幕), 空(全部)
    sort_by = request.args.get('sort_by', 'release') # 默认按发布日期
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by: 0:s:系列ID:过滤条件
    filter_str = f"0:s:{series_id}:{filter_val}"

    params = {
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 片商相关路由 =================

@app.route('/maker/<maker_id>')
def maker_page(maker_id):
    """片商详情页"""
    return render_template('maker_home.html', maker_id=maker_id)


@app.route('/api/maker/<maker_id>', methods=['GET'])
def api_get_maker_info(maker_id):
    """获取片商基本信息"""
    try:
        data = jav_client._get(f"/v1/makers/{maker_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/maker/movies', methods=['GET'])
def api_get_maker_movies():
    """获取片商下的影片列表 (支持筛选和排序)"""
    maker_id = request.args.get('maker_id')
    if not maker_id:
        return jsonify({"success": 0, "error": "缺少 maker_id"}), 400

    # 注意：片商类型可能为 0~4，但 filter_by 的第一段是视频类型，这里需要根据片商的 type 来设置？
    # 但抓包显示 filter_by=3:m:nq4a:m，其中 3 是视频类型（FC2），m 表示 maker，nq4a 是 ID，最后 m 是筛选条件。
    # 为了简化，我们从请求中获取视频类型参数，默认为 0（有码），但更好的做法是让前端传递 type。
    req_type = request.args.get('type', '0')  # 默认 0，但片商可能有自己的类型
    filter_val = request.args.get('filter_by', '')  # p, m, c 或空
    sort_by = request.args.get('sort_by', 'release')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by: 视频类型:m:片商ID:过滤条件
    filter_str = f"{req_type}:m:{maker_id}:{filter_val}"

    params = {
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 发行商相关路由 =================

@app.route('/publisher/<publisher_id>')
def publisher_page(publisher_id):
    """发行商详情页"""
    return render_template('publisher_home.html', publisher_id=publisher_id)


@app.route('/api/publisher/<publisher_id>', methods=['GET'])
def api_get_publisher_info(publisher_id):
    """获取发行商基本信息"""
    try:
        data = jav_client._get(f"/v1/publishers/{publisher_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/publisher-movies', methods=['GET'])
def api_get_publisher_movies():
    """获取发行商下的影片列表 (支持筛选和排序)"""
    publisher_id = request.args.get('publisher_id')
    if not publisher_id:
        return jsonify({"success": 0, "error": "缺少 publisher_id"}), 400

    # 发行商视频类型（从请求获取，默认为0）
    req_type = request.args.get('type', '0')
    filter_val = request.args.get('filter_by', '')   # p, m, c 或空
    sort_by = request.args.get('sort_by', 'release')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by: 视频类型:p:发行商ID:过滤条件
    filter_str = f"{req_type}:p:{publisher_id}:{filter_val}"

    params = {
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 导演相关路由 =================

@app.route('/director/<director_id>')
def director_page(director_id):
    """导演详情页"""
    return render_template('director_home.html', director_id=director_id)


@app.route('/api/director/<director_id>', methods=['GET'])
def api_get_director_info(director_id):
    """获取导演基本信息"""
    try:
        data = jav_client._get(f"/v1/directors/{director_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/director/movies', methods=['GET'])
def api_get_director_movies():
    """获取导演下的影片列表（支持筛选和排序）"""
    director_id = request.args.get('director_id')
    if not director_id:
        return jsonify({"success": 0, "error": "缺少 director_id"}), 400

    # 视频类型（从请求中获取，默认为0）
    req_type = request.args.get('type', '0')
    filter_val = request.args.get('filter_by', '')   # p, m, c 或空
    sort_by = request.args.get('sort_by', 'release')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    # 构造 filter_by: 视频类型:d:导演ID:过滤条件
    filter_str = f"{req_type}:d:{director_id}:{filter_val}"

    params = {
        "filter_by": filter_str,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/movies/tags", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 女演员有码列表 =================

@app.route('/actors')
def actors_page():
    tab = request.args.get('tab', 'recommend')  # 默认推荐
    return render_template('actors.html', active_tab=tab)

@app.route('/actresses')
def actresses_mosaic_page():
    return redirect(url_for('actors_page', tab='actress'))

@app.route('/api/actresses', methods=['GET'])
def api_get_actresses():
    """获取有码女演员列表（支持筛选）"""
    # 固定参数：有码(type=0)、女性(gender=0)
    req_type = 0
    gender = 0

    # 分页参数
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)

    # 筛选参数（范围，格式如 "19,39"）
    age = request.args.get('age', '')
    height = request.args.get('height', '')
    cup = request.args.get('cup', '')
    bust = request.args.get('bust', '')
    waist = request.args.get('waist', '')
    hips = request.args.get('hips', '')

    # 构建请求参数
    params: dict[str, int | str] = {
        "type": req_type,
        "gender": gender,
        "page": page,
        "limit": limit
    }

    # 添加可选筛选参数（如果非空）
    if age:
        params["age"] = age
    if height:
        params["height"] = height
    if cup:
        params["cup"] = cup
    if bust:
        params["bust"] = bust
    if waist:
        params["waist"] = waist
    if hips:
        params["hips"] = hips

    try:
        data = jav_client._get("/v1/actors", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/actors/male')
def actors_male_page():
    return redirect(url_for('actors_page', tab='male'))

@app.route('/api/actors/male', methods=['GET'])
def api_get_actors_male():
    """获取有码男演员列表（无筛选）"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    params = {"type": 0, "gender": 1, "page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/actors", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/actors/uncensored')
def actors_uncensored_page():
    return redirect(url_for('actors_page', tab='uncensored'))

@app.route('/api/actors/uncensored', methods=['GET'])
def api_get_actors_uncensored():
    """获取无码演员列表（无筛选）"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    params = {"type": 1, "gender": "all", "page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/actors", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 欧美演员 API =================

@app.route('/api/actors/eu/female', methods=['GET'])
def api_get_actors_eu_female():
    """获取欧美女演员列表（无筛选）"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    params = {"type": 2, "gender": 0, "page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/actors", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/actors/eu/male', methods=['GET'])
def api_get_actors_eu_male():
    """获取欧美男演员列表（无筛选）"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    params = {"type": 2, "gender": 1, "page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/actors", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


# ================= 系列列表页面相关路由 =================

@app.route('/series')
def series_page_list():
    """渲染系列列表主页（包含番号和有码选项卡）"""
    tab = request.args.get('tab', 'letters')
    return render_template('series.html', active_tab=tab)


@app.route('/api/series/letters', methods=['GET'])
def api_get_series_letters():
    """获取系列番号列表"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {"page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/series/letters", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/series', methods=['GET'])
def api_get_series_list():
    """获取系列（如：有码）列表"""
    req_type = request.args.get('type', '0')  # 默认0为有码
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {"type": req_type, "page": page, "limit": limit}
    try:
        data = jav_client._get("/v1/series", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= AV资讯相关路由 =================

@app.route('/articles')
def articles_page():
    """AV资讯列表页"""
    return render_template('articles.html')

@app.route('/article/<article_id>')
def article_detail_page(article_id):
    """AV资讯详情页"""
    return render_template('article_detail.html', article_id=article_id)

@app.route('/api/articles', methods=['GET'])
def api_get_articles():
    """获取AV资讯列表"""
    author_id = request.args.get('author_id', '')
    category_id = request.args.get('category_id', '')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 12, type=int)

    params = {
        "author_id": author_id,
        "category_id": category_id,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v1/articles", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/article/<article_id>', methods=['GET'])
def api_get_article_detail(article_id):
    """获取单篇AV资讯详情"""
    try:
        data = jav_client._get(f"/v1/articles/{article_id}")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 找磁链相关路由 =================

@app.route('/search/magnet')
def search_magnet_page():
    """找磁链搜索页面"""
    return render_template('search_magnet.html')


@app.route('/api/search/magnet', methods=['GET'])
def api_search_magnet():
    """磁链搜索 API（对接 /v1/search_magnet）"""
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({"success": 1, "data": {"magnets": [], "current_page": 1}})

    sort_by = request.args.get('sort_by', 'relevance')   # relevance / created / files / size
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "q": q,
        "sort_by": sort_by,
        "from_recent": "true",
        "page": page,
        "limit": limit
    }

    try:
        data = jav_client._get("/v1/search_magnet", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 片商列表相关路由 =================

@app.route('/makers')
def makers_page():
    """片商列表页面"""
    tab = request.args.get('tab', 'censored')  # 默认有码
    return render_template('makers.html', active_tab=tab)


@app.route('/api/makers', methods=['GET'])
def api_get_makers():
    """获取片商列表（支持类型和分页）"""
    req_type = request.args.get('type', '0')   # 0有码 1无码 2欧美 3FC2 4动漫
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    try:
        data = jav_client._get("/v1/makers", params={"type": req_type, "page": page, "limit": limit})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 导演列表相关路由 =================

@app.route('/directors')
def directors_page():
    """导演列表页面"""
    tab = request.args.get('tab', 'censored')  # 默认有码
    return render_template('directors.html', active_tab=tab)


@app.route('/api/directors', methods=['GET'])
def api_get_directors():
    """获取导演列表（支持类型和分页）"""
    req_type = request.args.get('type', '0')   # 0有码 1无码 2欧美 3FC2 4动漫
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    try:
        data = jav_client._get("/v1/directors", params={"type": req_type, "page": page, "limit": limit})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 往期佳片相关路由 =================

@app.route('/recommend-periods')
def recommend_periods_page():
    """往期佳片页面"""
    return render_template('recommend_periods.html')


@app.route('/api/recommend-periods', methods=['GET'])
def api_get_recommend_periods():
    """获取往期佳片期数列表"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)
    try:
        data = jav_client._get("/v1/movies/recommend_periods", params={"page": page, "limit": limit})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/recommend-period', methods=['GET'])
def api_get_recommend_period():
    """获取特定期数的影片列表"""
    period = request.args.get('period', type=int)
    if not period:
        return jsonify({"success": 0, "error": "缺少 period 参数"}), 400
    try:
        data = jav_client._get("/v1/movies/recommend", params={"period": period})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 相关清单 =================

@app.route('/api/movie/<movie_id>/related-lists', methods=['GET'])
def api_get_related_lists(movie_id):
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 12, type=int)
    try:
        data = jav_client._get("/v1/lists/related", params={"movie_id": movie_id, "page": page, "limit": limit})
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 我的想看页面 =================
@app.route('/user/watchlist')
def user_watchlist_page():
    return render_template('user_watchlist.html')

@app.route('/api/user/watchlist', methods=['GET'])
def api_get_user_watchlist():
    """获取我的想看列表（代理后端接口）"""
    status = request.args.get('status', 'want_watch')
    req_type = request.args.get('type', 'all')
    sort_by = request.args.get('sort_by', 'create')
    order_by = request.args.get('order_by', 'desc')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "status": status,
        "type": req_type,
        "sort_by": sort_by,
        "order_by": order_by,
        "page": page,
        "limit": limit,
        "star": ""
    }
    try:
        data = jav_client._get("/v2/users/review_movies", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 影片详情页“想看”操作 =================
@app.route('/api/movie/<movie_id>/reviews', methods=['POST'])
def api_add_review(movie_id):
    """加入想看（POST 表单）"""
    status = request.form.get('status')
    score = request.form.get('score', 0)
    content = request.form.get('content', '')
    data = {
        'status': status,
        'score': score,
        'content': content
    }
    try:
        result = jav_client._post(f"/v1/movies/{movie_id}/reviews", data=data)
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/movie/<movie_id>/reviews/<review_id>', methods=['DELETE'])
def api_delete_review(movie_id, review_id):
    """删除想看（取消）"""
    try:
        result = jav_client._delete(f"/v1/movies/{movie_id}/reviews/{review_id}")
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 我的看过页面 =================
@app.route('/user/watched')
def user_watched_page():
    return render_template('user_watched.html')

@app.route('/api/user/watched', methods=['GET'])
def api_get_user_watched():
    """获取我的看过列表（代理后端接口）"""
    status = request.args.get('status', 'watched')
    req_type = request.args.get('type', 'all')
    sort_by = request.args.get('sort_by', 'create')
    order_by = request.args.get('order_by', 'desc')
    star = request.args.get('star', '')          # 评分筛选，可为空
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "status": status,
        "type": req_type,
        "sort_by": sort_by,
        "order_by": order_by,
        "star": star,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v2/users/review_movies", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 清单相关路由 =================

@app.route('/api/movie/<movie_id>/lists', methods=['GET'])
def api_get_movie_lists(movie_id):
    """获取当前影片相关的清单列表（含是否已加入标记）"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)
    try:
        data = jav_client._get("/v1/lists/simple", params={
            "movie_id": movie_id,
            "page": page,
            "limit": limit
        })
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/lists/<list_id>/movie/action', methods=['POST'])
def api_list_movie_action(list_id):
    """加入或移除影片到指定清单"""
    movie_id = request.form.get('movie_id')
    action = request.form.get('action')   # 'add' 或 'remove'
    if not movie_id or action not in ('add', 'remove'):
        return jsonify({"success": 0, "error": "缺少必要参数"}), 400
    try:
        # 直接转发到后端接口
        data = {"movie_id": movie_id, "name": action}
        result = jav_client._post(f"/v1/lists/{list_id}/movie_actions", data=data)
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/lists', methods=['POST'])
def api_create_list():
    """创建新清单（并自动将当前影片加入）"""
    movie_id = request.form.get('movie_id')
    name = request.form.get('name')
    if not movie_id or not name:
        return jsonify({"success": 0, "error": "缺少必要参数"}), 400
    try:
        data = {"movie_id": movie_id, "name": name}
        result = jav_client._post("/v1/lists", data=data)
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


# ================= 我的清单列表页面 =================
@app.route('/user/lists')
def user_lists_page():
    """我的清单列表页"""
    return render_template('user_lists.html')


@app.route('/api/user/lists', methods=['GET'])
def api_get_user_lists():
    """获取我的清单列表数据"""
    sort_by = request.args.get('sort_by', 'create')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "sort_by": sort_by,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v1/lists", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 清单重命名 & 删除 =================

@app.route('/api/lists/<list_id>', methods=['PATCH'])
def api_update_list(list_id):
    """重命名清单"""
    # 官方 API 使用 query 参数传递新名称
    name = request.args.get('name') or request.form.get('name')
    if not name:
        return jsonify({"success": 0, "error": "缺少 name 参数"}), 400
    try:
        result = jav_client._patch(f"/v1/lists/{list_id}", params={"name": name})
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/lists/<list_id>', methods=['DELETE'])
def api_delete_list(list_id):
    """删除清单"""
    try:
        result = jav_client._delete(f"/v1/lists/{list_id}")
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 我的收藏 - 演员 =================

@app.route('/user/collected/actors')
def user_collected_actors_page():
    """渲染我的收藏演员页面"""
    return render_template('user_collected_actors.html')

@app.route('/api/actor/<actor_id>/collect', methods=['POST'])
def api_actor_collect(actor_id):
    """单个演员收藏/取消收藏接口"""
    data = request.json or {}
    action = data.get('action', 'collect')  # 'collect' 或 'uncollect'
    try:
        res = jav_client.collect_actor(actor_id, action)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

@app.route('/api/user/collected/actors', methods=['GET'])
def api_get_user_collected_actors():
    """获取我收藏的演员列表"""
    req_type = request.args.get('type', 'all')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    try:
        res = jav_client.get_collected_actors(req_type=req_type, page=page, limit=limit)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

@app.route('/api/user/collected/actors/batch_uncollect', methods=['POST'])
def api_batch_uncollect_collected_actors():
    """批量取消收藏演员接口"""
    data = request.json or {}
    actor_ids = data.get('ids', [])
    if not actor_ids:
        return jsonify({"success": 0, "message": "未选择任何演员"})
    try:
        res = jav_client.batch_uncollect_actors(actor_ids)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

# ================= 清单收藏相关路由 =================

@app.route('/api/list/<list_id>/collect', methods=['POST'])
def api_list_collect(list_id):
    """收藏或取消收藏清单"""
    data = request.json or {}
    action = data.get('action', 'collect')   # 'collect' 或 'uncollect'
    if action not in ('collect', 'uncollect'):
        return jsonify({"success": 0, "error": "action 参数必须是 collect 或 uncollect"}), 400

    try:
        # 调用后端接口，使用 files 参数模拟 multipart/form-data
        result = jav_client._post(
            f"/v1/lists/{list_id}/collect_actions",
            files={"name": (None, action)}
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/user/collected/lists', methods=['GET'])
def api_get_user_collected_lists():
    """获取我收藏的清单列表"""
    sort_by = request.args.get('sort_by', 'create')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    params = {
        "sort_by": sort_by,
        "page": page,
        "limit": limit
    }
    try:
        data = jav_client._get("/v1/users/collected_lists", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/user/collected/lists')
def user_collected_lists_page():
    """渲染我收藏的清单页面"""
    return render_template('user_collected_lists.html')

# 个人信息
@app.route('/user')
def user_page():
    """用户个人主页（前端异步加载数据）"""
    return render_template('user.html')

@app.route('/api/users', methods=['GET'])
def api_get_user_info():
    try:
        data = jav_client._get("/v1/users")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)}), 500

@app.route('/api/users/additional', methods=['GET'])
def api_get_user_additional():
    try:
        data = jav_client._get("/v1/users/additional")
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)}), 500

# ================= 看短评相关路由 =================

@app.route('/reviews')
def reviews_page():
    """渲染看短评主页"""
    return render_template('reviews.html')


@app.route('/api/reviews', methods=['GET'])
def api_get_reviews():
    """获取热门短评列表代理接口"""
    period = request.args.get('period', 'latest')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)

    try:
        data = jav_client.get_hot_reviews(period=period, page=page, limit=limit)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 看短评相关路由（新版） =================

@app.route('/reviews/discover')
def reviews_discover_page():
    """新版看短评页面（discover 发现流）"""
    return render_template('reviews_discover.html')

@app.route('/api/reviews/discover', methods=['GET'])
def api_get_reviews_discover():
    """
    新版看短评 API 代理：
    - mode=random  -> GET /v1/reviews/discover
    - mode=weekly / monthly -> GET /v1/reviews/ranking?period=...&page=...
    """
    mode = request.args.get('mode', 'random')
    page = request.args.get('page', 1, type=int)

    try:
        if mode in ('weekly', 'monthly'):
            data = jav_client.get_reviews_ranking(period=mode, page=page)
        else:
            data = jav_client.get_reviews_discover()
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# 评论点赞
@app.route('/api/movie/<movie_id>/reviews/<review_id>/like', methods=['POST'])
def api_review_like(movie_id, review_id):
    """点赞或取消点赞评论（toggle）"""
    try:
        # 官方接口无需 body，直接 POST 即可
        result = jav_client._post(f"/v1/movies/{movie_id}/reviews/{review_id}/like")
        return jsonify(result)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 我的收藏 - 番号 =================

@app.route('/user/collected/codes')
def user_collected_codes_page():
    """渲染我的收藏番号页面"""
    return render_template('user_collected_codes.html')

@app.route('/api/user/collected/codes', methods=['GET'])
def api_get_user_collected_codes():
    """获取我收藏的番号列表"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    try:
        res = jav_client.get_collected_codes(page=page, limit=limit)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

@app.route('/api/code/<code_id>/collect', methods=['POST'])
def api_code_collect(code_id):
    """单个番号收藏/取消收藏接口"""
    data = request.json or {}
    action = data.get('action', 'collect')  # 'collect' 或 'uncollect'
    try:
        res = jav_client.collect_code(code_id, action)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

# ================= 我的系列收藏路由 =================

@app.route('/user/collected/series')
def user_collected_series_page():
    """渲染我的收藏系列页面"""
    return render_template('user_collected_series.html')

@app.route('/api/user/collected/series', methods=['GET'])
def api_get_collected_series():
    """获取我收藏的系列列表数据"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    try:
        data = jav_client.get_collected_series(page=page, limit=limit)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

@app.route('/api/series/<series_id>/collect', methods=['POST'])
def api_collect_series(series_id):
    """处理收藏/取消收藏系列的操作"""
    data = request.get_json() or {}
    action = data.get('action', 'collect')
    try:
        res = jav_client.collect_series(series_id, action)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 我的收藏 - 导演 =================
@app.route('/user/collected/directors')
def user_collected_directors_page():
    """渲染我的收藏导演页面"""
    return render_template('user_collected_directors.html')

@app.route('/api/user/collected/directors', methods=['GET'])
def api_get_user_collected_directors():
    """获取我收藏的导演列表"""
    req_type = request.args.get('type', 'all')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 30, type=int)
    try:
        res = jav_client.get_collected_directors(req_type=req_type, page=page, limit=limit)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

@app.route('/api/director/<director_id>/collect', methods=['POST'])
def api_director_collect(director_id):
    """单个导演收藏/取消收藏接口"""
    data = request.json or {}
    action = data.get('action', 'collect')  # 'collect' 或 'uncollect'
    try:
        res = jav_client.collect_director(director_id, action)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

# ================= 片商收藏相关路由 =================

@app.route('/user/collected/makers')
def user_collected_makers_page():
    """渲染我收藏的片商页面"""
    return render_template('user_collected_makers.html')

@app.route('/api/maker/<maker_id>/collect', methods=['POST'])
def api_maker_collect(maker_id):
    """单个片商收藏/取消收藏接口"""
    data = request.json or {}
    action = data.get('action', 'collect')  # 'collect' 或 'uncollect'
    try:
        res = jav_client.collect_maker(maker_id, action)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

@app.route('/api/user/collected/makers', methods=['GET'])
def api_get_user_collected_makers():
    """获取我收藏的片商列表"""
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)
    try:
        res = jav_client.get_collected_makers(page=page, limit=limit)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": 0, "message": str(e)})

# ================= 识图 =================

@app.route('/search/image')
def search_image():
    """以图识图独立页面"""
    return render_template('search_image.html')

# ================= 解密图片 =================

def _fetch_image_payload(url: str, headers: dict) -> bytes:
    with _download_semaphore:
        with _session.get(url, headers=headers, timeout=(5, 30), stream=True) as resp:
            resp.raise_for_status()
            return b"".join(resp.iter_content(chunk_size=8192))


def _decode_image_payload(payload: bytes):
    """
    - 已是合法图片 → 原样返回，不解密
    - 否则首字节为 key，逐字节 XOR
    """
    if not payload or len(payload) < 4:
        raise ValueError("加密数据过短")

    pre_mime = image_mime(payload)
    if pre_mime:
        return payload, pre_mime

    key = payload[0]
    decrypted = bytes(b ^ key for b in payload[1:])

    mime = image_mime(decrypted)
    if not mime:
        raise ValueError("解密后不是已知图片格式")

    return decrypted, mime


def _with_fresh_param(url: str) -> str:
    """给 URL 追加时间戳参数，用于不完整时重新请求。"""
    sep = '&' if '?' in url else '?'
    return f"{url}{sep}_lj_cover={int(time.time() * 1000)}"


# ================= 图片识别与完整性校验 =================

_END_SIGNATURE_WINDOW = 64          # 末尾签名搜索窗口
_SMALL_IMAGE_THRESHOLD = 1024       # 小于该值直接视为完整
_PNG_IEND_SIG = b'IEND\xaeB`\x82'   # PNG IEND chunk 尾部 8 字节

# 魔数：
# JPEG: FF D8 FF
# PNG : 89 50 4E 47
# WEBP: 52 49 46 46 (RIFF)
_IMAGE_SIGNATURES = (
    ('image/jpeg', b'\xff\xd8\xff'),
    ('image/png',  b'\x89PNG'),
    ('image/webp', b'RIFF'),
)

# JPEG SOF 帧标记：C0-C3, C5-C7, C9-CB, CD-CF
_JPEG_FRAME_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
})


def image_mime(data: bytes) -> str:
    """按字节魔数识别图片类型；WebP 额外检查 'WEBP' 标记。"""
    if not data or len(data) < 4:
        return ''
    for mime, sig in _IMAGE_SIGNATURES:
        if data[:len(sig)] == sig:
            if mime == 'image/webp':
                if len(data) < 12 or data[8:12] != b'WEBP':
                    return ''
            return mime
    return ''


def _has_signature_near_end(data: bytes, sig: bytes) -> bool:
    """在末尾 _END_SIGNATURE_WINDOW 字节内查找签名。"""
    start = max(0, len(data) - _END_SIGNATURE_WINDOW)
    for i in range(len(data) - len(sig), start - 1, -1):
        if data[i:i + len(sig)] == sig:
            return True
    return False


def _is_complete_jpeg(data: bytes) -> bool:
    """解析 JPEG 段结构：必须有 SOF 帧标记、SOS，且 EOI 后剩余 <= 64 字节。"""
    n = len(data)
    i = 2
    has_frame = False
    has_sos = False

    while i < n:
        if data[i] != 0xFF:
            return False
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            return False

        marker = data[i]
        i += 1

        if marker == 0:
            return False
        if marker == 0xD9:  # EOI
            return has_frame and has_sos and (n - i) <= _END_SIGNATURE_WINDOW
        if marker == 0xD8 or 0xD0 <= marker <= 0xD7:
            return False
        if marker == 0x01:
            continue
        if marker < 0xC0 or i + 2 > n:
            return False

        length = (data[i] << 8) | data[i + 1]
        if length < 2 or i + length > n:
            return False

        if marker in _JPEG_FRAME_MARKERS:
            has_frame = True

        i += length

        if marker == 0xDA:  # SOS
            has_sos = True
            while i < n - 1:
                if data[i] != 0xFF:
                    i += 1
                    continue
                nxt = data[i + 1]
                if nxt == 0 or 0xD0 <= nxt <= 0xD7:
                    i += 2
                    continue
                if nxt == 0xFF:
                    i += 1
                    continue
                break
            if i >= n - 1:
                return False

    return False


def is_complete_image(data: bytes) -> bool:
    if not data:
        return False

    mime = image_mime(data)
    if not mime:
        return False

    if len(data) < _SMALL_IMAGE_THRESHOLD:
        return True

    if mime == 'image/jpeg':
        return _is_complete_jpeg(data)

    if mime == 'image/png':
        return _has_signature_near_end(data, _PNG_IEND_SIG)

    if mime == 'image/webp':
        size = struct.unpack_from('<I', data, 4)[0]
        total = size + 8
        return total <= len(data) and total >= len(data) - _END_SIGNATURE_WINDOW

    return True

@app.route('/api/image')
def image():
    url = request.args.get('url')
    if not url:
        return jsonify({"success": 0, "error": "缺少 url 参数"}), 400
    if 'c0.jdbstatic.com' in url:
        return redirect(url)

    headers = {
        "user-agent": "Dart/3.14 (dart:io)",
        "accept-encoding": "identity",
        "Connection": "keep-alive",
        "host": urlparse(url).netloc,
    }

    last_exception = None
    max_network_retries = 3

    # 先原 URL，再 fresh URL；解密失败 / 不完整都会进入下一次 fresh 尝试
    for attempt_url in (url, _with_fresh_param(url)):
        for attempt in range(1, max_network_retries + 1):
            try:
                payload = _fetch_image_payload(attempt_url, headers)
                decrypted, mime = _decode_image_payload(payload)

                if not is_complete_image(decrypted):
                    last_exception = ValueError("图片不完整")
                    break  # 换 fresh URL，不再重试当前 URL

                response = Response(decrypted, mimetype=mime)
                response.headers['Cache-Control'] = 'public, max-age=2592000'
                return response

            except requests.exceptions.HTTPError as e:
                if e.response is not None and 400 <= e.response.status_code < 500:
                    app.logger.error("图片最终失败(4xx): url=%s status=%s", url, e.response.status_code)
                    return jsonify({"success": 0, "error": f"下载失败: HTTP {e.response.status_code}"}), 502
                last_exception = e
                if attempt < max_network_retries:
                    time.sleep(0.3 * attempt)

            except Exception as e:
                # 解密失败：记录后换 fresh URL
                last_exception = e
                break

    app.logger.error("图片最终失败: url=%s err=%s", url, last_exception)
    return jsonify({"success": 0, "error": f"下载/解密失败: {last_exception}"}), 500

# ================= 内置识图（演员 & 影片） =================

@app.route('/api/search/image', methods=['POST'])
def api_search_image():
    """以图识图：转发前端上传的图片到后端 /v2/search_image"""
    target = request.args.get('target', 'movie')
    if target not in ('movie', 'actor'):
        return jsonify({"success": 0, "error": "target 必须是 movie 或 actor"}), 400

    if 'image' not in request.files:
        return jsonify({"success": 0, "error": "缺少图片文件"}), 400

    f = request.files['image']
    if not f or not f.filename:
        return jsonify({"success": 0, "error": "文件为空"}), 400

    image_bytes = f.read()
    if not image_bytes:
        return jsonify({"success": 0, "error": "图片内容为空"}), 400
    # 简单限制 20MB，防止内存爆掉
    if len(image_bytes) > 20 * 1024 * 1024:
        return jsonify({"success": 0, "error": "图片过大（>20MB）"}), 400

    filename = f.filename
    mime_type = f.mimetype or "image/jpeg"

    try:
        data = jav_client.search_image(image_bytes, filename, mime_type, target=target)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 版本信息 =================

@app.context_processor
def inject_version():
    return {
        "APP_VERSION": cfg.VERSION,
        "APP_BUILD_DATE": getattr(cfg, "BUILD_DATE", ""),
        "APP_GITHUB_URL": getattr(cfg, "GITHUB_URL", ""),
    }

# ================= 文档 =================

@app.route('/api/docs')
def api_docs_page():
    """API 文档页"""
    return render_template('api_docs.html', api_docs=API_DOCS)

# ================= 手气不错 =================

@app.route('/lucky')
def lucky_page():
    """手气不错页面"""
    return render_template('lucky.html')


@app.route('/api/lucky', methods=['GET'])
def api_get_lucky():
    """手气不错：随机推荐一批影片"""
    try:
        data = jav_client.lucky_movies()
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 高级搜索 =================

@app.route('/search/advanced')
def search_advanced_page():
    """高级搜索页面"""
    return render_template('search_advanced.html')


@app.route('/api/search/advanced', methods=['GET'])
def api_advanced_search():
    """
    高级搜索代理 → GET /api/v1/advanced_search
    参数完全按抓包对齐：
      type                    0有码 1无码 2欧美 3FC2 4动漫
      qm                      all / any（关键字符合：全部/任一）
      sort_by                 relevance / release
      page / limit
      q                       关键词（可空）
      released_start/end      YYYY-MM
      score_min/score_max     0~5，可空
      actor_ids               逗号分隔多选
      maker_id/series_id/director_id/publisher_id   各自单选
      tag_ids                 逗号分隔多选
      can_play/downloadable/has_cnsub/is_single/has_preview_images/has_preview_video
                              值为 "1" 表示启用
    """
    req_type = request.args.get('type', '0')
    qm = request.args.get('qm', 'all')
    sort_by = request.args.get('sort_by', 'relevance')
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 24, type=int)
    q = request.args.get('q', '').strip()

    params = {
        "type": req_type,
        "qm": qm,
        "sort_by": sort_by,
        "page": page,
        "limit": limit,
    }

    # 可选字符串参数：非空才传
    for key in (
        "released_start", "released_end",
        "score_min", "score_max",
        "actor_ids", "maker_id", "series_id", "director_id", "publisher_id",
        "tag_ids",
    ):
        val = request.args.get(key, '').strip()
        if val:
            params[key] = val

    if q:
        params["q"] = q

    # 布尔条件：值为 "1" 才传
    for flag in (
        "can_play", "downloadable", "has_cnsub", "is_single",
        "has_preview_images", "has_preview_video",
    ):
        if request.args.get(flag) == "1":
            params[flag] = "1"

    try:
        data = jav_client._get("/v1/advanced_search", params=params)
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500


@app.route('/api/search/advanced/suggestions', methods=['GET'])
def api_search_advanced_suggestions():
    """
    高级搜索：人物/厂商建议下拉代理
    参数：
      kind   actor / maker / series / director / publisher
      q      关键词
      type   视频类型
    """
    kind = request.args.get('kind', '')
    q = request.args.get('q', '').strip()
    req_type = request.args.get('type', '0')

    valid_kinds = ('actor', 'maker', 'series', 'director', 'publisher')
    if kind not in valid_kinds:
        return jsonify({"success": 0, "error": f"kind 必须为 {valid_kinds}"}), 400
    if not q:
        return jsonify({"success": 1, "data": {"kind": kind, "items": []}})

    try:
        data = jav_client._get(
            "/v1/advanced_search/suggestions",
            params={"kind": kind, "q": q, "type": req_type}
        )
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "error": str(e)}), 500

# ================= 登录与验证码相关路由 =================

@app.route('/login')
def login_page():
    """登录页面（支持 ?next=/xxx 登录后跳转）"""
    next_url = request.args.get('next', '/')
    if not next_url.startswith('/'):
        next_url = '/'
    return render_template(
        'login.html',
        next_url=next_url,
    )


@app.route('/api/auth/captcha', methods=['POST', 'GET'])
def api_get_captcha():
    """获取图形验证码"""
    try:
        data = jav_client.get_captcha()
        return jsonify(data)
    except Exception as e:
        return jsonify({"success": 0, "message": f"获取验证码失败: {e}"}), 500


@app.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    """提交账号、密码与验证码登录"""
    body = request.get_json(silent=True) or request.form or {}
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    captcha_key = (body.get('captcha_key') or '').strip()
    captcha = (body.get('captcha') or '').strip()

    if not username or not password:
        return jsonify({"success": 0, "message": "请输入用户名和密码"}), 400
    if not captcha_key or not captcha:
        return jsonify({"success": 0, "message": "请先获取并输入验证码"}), 400

    try:
        data = jav_client.login_with_captcha(
            username=username,
            password=password,
            captcha_key=captcha_key,
            captcha=captcha,
        )
        status_code = 200 if data.get("success") == 1 else 400
        return jsonify(data), status_code
    except Exception as e:
        return jsonify({"success": 0, "message": f"登录请求异常: {e}"}), 500


if __name__ == '__main__':
    app.run(debug=True, host=cfg.HOST, port=cfg.PORT)