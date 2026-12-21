import requests
import json
import time
import re
from os import listdir
from os.path import isfile, join
from flask import Blueprint, render_template, request, redirect, url_for, send_from_directory, jsonify, flash
from flask_login import login_required

from constants import *
from constants import get_mam_id
from mam_session import mam_request
from settings import SettingsDB

from cache import CacheDB, normalize_account_stats
db = CacheDB()

from logger import setup_logger
logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
# THUMBNAIL FUNCTIONS (migrated from mam_login.py)
#----------------------------------------------------------------------------#

def get_image_info(image_url) -> dict | bool:
    """Parse MAM image URL and extract image metadata"""
    info = re.search(r'https://cdn.myanonamouse.net/tor/poster_mini.php/(\d+)/(\D+)', image_url)
    if info:
        image_info = {
            'url': info.group(0),
            'imageID': info.group(1),
            'imageFormat': info.group(2),
            'filename': f"{info.group(1)}.{info.group(2)}",
            'cachedLocation': THUMBNAIL_CACHE_DIR + f'{info.group(1)}.{info.group(2)}'
        }
    else:
        image_info = False
    return image_info

def is_image_in_cache(image_id) -> bool:
    """Check if thumbnail is already cached locally"""
    cached_images = [f for f in listdir(THUMBNAIL_CACHE_DIR) if isfile(join(THUMBNAIL_CACHE_DIR, f))]
    for file in cached_images:
        if image_id in file:
            return True
    return False

def get_thumbnail(image_url) -> str:
    """Get thumbnail filename - returns cached image or placeholder.
    
    Note: Selenium-based thumbnail downloading is disabled to prevent MAM account locks
    due to CAPTCHA challenges. This function now only serves cached thumbnails or placeholders.
    """
    logger.debug(f"Thumbnail requested for: {image_url}")
    try:
        image_info = get_image_info(image_url)
        if image_info:
            if is_image_in_cache(image_info['imageID']):
                logger.debug(f"Thumbnail {image_info['imageID']} loaded from cache!")
                return image_info['filename']
            else:
                # Return placeholder - Selenium login disabled to prevent account locks
                logger.debug("Thumbnail not in cache, serving placeholder cover")
                return PLACEHOLDER_COVER_FILENAME
        else:
            logger.debug("No thumbnail URL found, using placeholder")
            return PLACEHOLDER_COVER_FILENAME
    except Exception as e:
        logger.exception(f"Error getting thumbnail: {e}")
        return PLACEHOLDER_COVER_FILENAME

#----------------------------------------------------------------------------#
# FLASK BLUEPRINT
#----------------------------------------------------------------------------#

# Create Blueprint for MAM_API
mam_api = Blueprint('mam_api', __name__)

#----------------------------------------------------------------------------#
# GLOBAL VARS
#----------------------------------------------------------------------------#
# Torrent search criteria
# More information: https://www.myanonamouse.net/api/endpoint.php/1/tor/js/loadSearchJSONbasic.php

def create_search_payload(query: str, main_cats: list, start_number: int = 0, sort_type: str = "default", 
                          search_scope: str = "both", search_filter: str = "all") -> dict:
    """Create a fresh search payload to avoid global state mutation.
    
    Args:
        query: Search text
        main_cats: List of main category IDs (13=AudioBooks, 14=E-Books, 15=Musicology, 16=Radio)
        start_number: Pagination offset (0-based)
        sort_type: Sort order (default, titleAsc, titleDesc, seedersAsc, seedersDesc, dateAsc, dateDesc, sizeAsc, sizeDesc, etc.)
        search_scope: Where to search - "both" (title & author), "title" (title only), "author" (author only)
        search_filter: Filter type - "all", "fl" (free leech), "VIP", "active", "inactive", etc.
    
    Returns:
        Fresh search payload dictionary
    """
    # Determine search scope (where to search)
    srch_in = {
        "title": search_scope in ["both", "title"],
        "author": search_scope in ["both", "author"]
    }
    
    return {
        "description": "",  # Set to non-empty to include full description
        "dlLink": "",       # Set to get download hash
        "isbn": True,       # Include ISBN field if available
        "perpage": 100,     # Max results per page (5-100)
        "searchType": search_filter,  # all, active, inactive, fl, fl-VIP, VIP, nVIP, nMeta
        "tor": {
            "text": query,
            "srchIn": srch_in,  # WHERE to search (title/author/both)
            "searchIn": "torrents",  # WHAT to search (torrents, forums, etc.)
            "main_cat": main_cats,
            "sortType": sort_type,
            "startNumber": start_number
        },
        "thumbnail": True
    }

TORRENT_TABLE_HEADERS = [
    "Cover",
    "Title",
    "Author",
    "Format",
    "Language",
    "Free Leech",
    "VIP",
    "Filesize",
    "Seeds",
    "DLs",
    "Snatch",
    "Description"
]

# if COVERS_ENABLED:
#     TORRENT_TABLE_HEADERS.insert(0, "Cover")

#----------------------------------------------------------------------------#
# FUNCTIONS
#----------------------------------------------------------------------------#

def request_user_data() -> dict | None:
    response = mam_request("GET", f"{MAM_BASE_URL}/jsonLoad.php?snatch_summary")
    # Invalid MAM_ID or upstream error
    if response.status_code != 200:
        logger.error(f"MAM stats request failed with HTTP {response.status_code}")
        return None

    content_type = (response.headers.get("content-type") or "").lower()
    if "application/json" not in content_type:
        logger.error(f"MAM stats request returned non-JSON content-type: {content_type}")
        return None

    try:
        return normalize_account_stats(response.json())
    except ValueError as e:
        logger.error(f"MAM stats response JSON decode failed: {e}")
        return None

# Last failed stats fetch, so a broken MAM_ID doesn't hit MAM on every page load
_last_failed_stats_fetch = 0.0

def get_user_data(force: bool = False):
    global _last_failed_stats_fetch
    try:
        stats = db.get_account_stats()
        if stats != False:
            return stats
    except Exception as e:
        logger.error(f"Cache error in get_user_data: {e}. Fetching fresh data...")

    since_failure = time.time() - _last_failed_stats_fetch
    if not force and since_failure < STATS_RETRY_AFTER_FAILURE:
        logger.debug(f"Skipping MAM stats fetch, last attempt failed {int(since_failure)}s ago")
        return None

    try:
        account_stats = request_user_data()
    except requests.exceptions.RequestException as e:
        logger.error(f"MAM stats request failed: {e}")
        account_stats = None

    # Check if account stats were retrieved correctly
    if not account_stats:
        _last_failed_stats_fetch = time.time()
        logger.error("An error occurred when trying to fetch user account stats from MAM")
        logger.error("This is most likely due to an invalid MyAnonamouse session ID, if this issue persists try generating a new MAM_ID")
        return None

    _last_failed_stats_fetch = 0.0
    try:
        db.cache_account_stats(account_stats)
    except Exception as e:
        logger.error(f"Failed to cache account stats: {e}")
    return account_stats
    
def fetch_additional_pages(results, query, main_cats, sort_type="default", search_scope="both", search_filter="all") -> dict:
    """Fetch ALL remaining pages if results exceed 100 items.
    
    Args:
        results: Initial results from first page
        query: Search query text
        main_cats: Main category IDs
        sort_type: Sort order to maintain consistency
        search_scope: Search scope (both/title/author)
        search_filter: Filter type (all/fl/VIP/active)
    
    Returns:
        Complete results with all pages fetched
    """
    # Use correct field name from API docs
    total_found = results.get('total_found', results.get('found', 0))  # Fallback for API changes
    
    if results['total'] < total_found:
        # Calculate pages needed (first page already fetched)
        further_searches_required = int(total_found / 100)
        logger.info(f"Query '{query}' has {total_found} results, fetching {further_searches_required} additional page(s)...")
        
        for page_num in range(further_searches_required):
            # Add delay between paginated requests to prevent rate limiting
            if page_num > 0:  # No delay before first additional request
                time.sleep(0.5)  # 500ms delay between pagination requests
            
            # Create fresh payload with incremented startNumber
            start_number = (page_num + 1) * 100
            search_payload = create_search_payload(query, main_cats, start_number, sort_type, search_scope, search_filter)
            
            try:
                response = mam_request("POST", f"{MAM_BASE_URL}/tor/js/loadSearchJSONbasic.php", json=search_payload)
            except requests.exceptions.RequestException as e:
                logger.error(f"Error fetching page {page_num + 2} for '{query}': {e}")
                break
            
            if response and response.status_code == 200:
                try:
                    extra_results = response.json()
                    results['data'] = results['data'] + extra_results['data']
                    logger.info(f"Fetched page {page_num + 2}, now have {len(results['data'])} results")
                except Exception as e:
                    logger.exception(f"Error fetching page {page_num + 2} for '{query}': {e}")
                    break  # Stop pagination on error
            else:
                logger.error(f"HTTP {response.status_code if response else 'timeout'} fetching page {page_num + 2}")
                break
        
        results['total'] = total_found
        return results
    else:
        return results

def mam_torrent_search(query, formats: list, page: int = 1, fetch_all: bool = False, 
                       sort_type: str = "default", search_scope: str = "both", 
                       search_filter: str = "all", force_ignore_cache: bool = False) -> dict:
    """Search MAM torrents with pagination and advanced filters.
    
    Args:
        query: Search query text
        formats: List of format names ("ebooks", "audiobooks", etc.)
        page: Page number to fetch (1-based, default: 1)
        fetch_all: If True, fetch ALL pages at once (old behavior)
        sort_type: Sort order (default, seedersDesc, dateDesc, etc.)
        search_scope: Where to search (both/title/author)
        search_filter: Filter type (all/fl/VIP/active)
        force_ignore_cache: Bypass cache and make fresh request
    
    Returns:
        Results dictionary with data, pagination metadata
    """
    # Get main_cat codes from requested formats
    main_cats = []
    for format in formats:
        # Capitalize format to match MAM_MAIN_CATS keys (e.g., "ebooks" -> "Ebooks")
        format_capitalized = format.capitalize()
        main_cats.append(MAM_MAIN_CATS[format_capitalized])

    # Check if query is already cached and not too old (only for page 1 full results)
    if not force_ignore_cache and page == 1 and fetch_all:
        try:
            if db.search_query_cache(query, main_cats):
                logger.info("Requested query found in cache! Cancelling new request...")
                cached_query = db.fetch_query_from_cache(query, main_cats)
                if cached_query:  # Verify fetch was successful
                    _remember_rows(cached_query['data'])
                    return cached_query['data']
                else:
                    logger.warning("Cache fetch returned None despite search hit, proceeding with fresh request")
        except Exception as e:
            logger.error(f"Cache error in search: {e}. Proceeding with fresh request...")

    # Calculate start_number from page (1-based page number)
    start_number = (page - 1) * 100
    
    # Make a new query to MAM with fresh payload (no global state mutation)
    search_payload = create_search_payload(query, main_cats, start_number, sort_type, search_scope, search_filter)
    
    logger.debug(f"Search payload: {json.dumps(search_payload, indent=2)}")

    # No automatic retries to go easy on the account
    try:
        response = mam_request("POST", f"{MAM_BASE_URL}/tor/js/loadSearchJSONbasic.php", json=search_payload)
        
        # Check response status
        if not response or response.status_code != 200:
            logger.error(f"MAM API returned status {response.status_code if response else 'timeout'}")
            logger.error(f"Response: {response.text if response else 'No response'}")
            return "ERROR"
            
    except requests.exceptions.ConnectionError as e:
        logger.error(f"Connection error when searching MAM: {e}")
        logger.error("This could be due to: session expiry, rate limiting, or network issues")
        return "ERROR"
    except requests.exceptions.Timeout as e:
        logger.error(f"Request timeout when searching MAM: {e}")
        return "ERROR"
    except Exception as e:
        logger.exception(f"Unexpected error during MAM search: {e}")
        return "ERROR"
    
    # Parse JSON response
    try:
        results = response.json()
    except Exception as e:
        logger.exception(f"Failed to parse MAM API JSON response: {e}")
        logger.error(f"Raw response: {response.text[:500]}...")
        return "ERROR"
    
    # Check for API errors
    if "error" in results:
        error_msg = results.get('error', 'Unknown error')
        if "Nothing returned, out of 0" in error_msg:
            logger.info(f"No results found for '{query}'")
            return "NO RESULTS FOUND"
        else:
            logger.error(f"MAM API error: {error_msg}")
            return "ERROR"
    
    # Validate response structure
    if "data" not in results:
        logger.error(f"MAM API response missing 'data' field. Keys: {results.keys()}")
        return "ERROR"

    # Get total results count
    total_found = results.get('total_found', results.get('found', 0))
    
    # Add pagination metadata
    results['pagination'] = {
        'current_page': page,
        'per_page': 100,
        'total_results': total_found,
        'total_pages': (total_found + 99) // 100,  # Ceiling division
        'has_more': results['total'] < total_found,
        'showing': len(results['data'])
    }
    
    # If fetch_all is True, retrieve all remaining pages (old behavior)
    if fetch_all and results['pagination']['has_more']:
        results = fetch_additional_pages(results, query, main_cats, sort_type, search_scope, search_filter)
        # Update pagination after fetching all
        results['pagination']['showing'] = len(results['data'])
        results['pagination']['current_page'] = results['pagination']['total_pages']
        results['pagination']['has_more'] = False

    # Extract authors names
    logger.debug(results)
    for x in range(len(results['data'])):
        if results['data'][x]['author_info'] and results['data'][x]['author_info'] != '':
            results['data'][x]['author_info'] = json.loads(results['data'][x]['author_info'])
            authors = []
            author_ids = []
            for author_id in results['data'][x]['author_info'].keys():
                authors.append(results['data'][x]['author_info'][author_id])
                author_ids.append(author_id)

            results['data'][x]['authors'] = authors
            results['data'][x]['author_ids'] = author_ids

    # Add tags required for caching functionality and save query
    results['mainCats'] = main_cats
    results['fromCache'] = False

    # Only cache full results (fetch_all=True)
    if fetch_all:
        query_data = {
            "query":query,
            "mainCats":main_cats,
            "data":results,
            "requestAt":time.time()
        }
        
        # Cache the query results with error handling
        try:
            db.cache_query(query_data)
        except Exception as e:
            logger.error(f"Failed to cache query results: {e}")
            # Continue anyway - caching failure shouldn't break search

    logger.debug(f"Search Results for {query}:\n{results}")
    _remember_rows(results)
    return results


def _remember_rows(results) -> None:
    """Keeps the freeleech/VIP flags for /api/torrents/add"""
    try:
        import search_rows
        search_rows.remember(results.get('data') if isinstance(results, dict) else None)
    except Exception as e:
        logger.debug(f"Could not remember search rows: {e}")

#----------------------------------------------------------------------------#
# TEMPLATE FILTERS
#----------------------------------------------------------------------------#
# src/href/background or css url() starting with a single /
_SITE_RELATIVE_URL = re.compile(
    r"""((?<![\w-])(?:src|href|background)\s*=\s*["']?|(?<![\w-])url\(\s*["']?)/(?!/)""",
    re.IGNORECASE)

@mam_api.app_template_filter('mam_links')
def mam_links(html):
    """Points relative MAM urls in descriptions at MAM instead of Momamouse"""
    if not isinstance(html, str):
        return html
    return _SITE_RELATIVE_URL.sub(lambda m: f"{m.group(1)}{MAM_BASE_URL}/", html)

#----------------------------------------------------------------------------#
# FLASK ROUTES
#----------------------------------------------------------------------------#
@mam_api.route('/mam_advanced_search')
@login_required
def render_mam_search_page():
    # Redirect admins to settings if MAM_ID is missing
    from flask_login import current_user
    if not get_mam_id() and current_user.role == 'admin':
        from flask import flash
        flash('Please set your MAM_ID to use MAM features.', 'warning')
        return redirect(url_for('settings.render_settings'))
    next_run, mam_stats = get_top_banner_info()
    current_mam_id = get_mam_id() or ""
    
    # Get search_bar_formats setting for default checkbox state
    app_settings = SettingsDB().get_settings("app")
    search_bar_formats = app_settings.get("search_bar_formats", ["Ebooks"])
    
    return render_template('torrent_search.html', page_title="MAM Advanced Search", welcome_message=get_random_welcome_message(),
                            mam_id=current_mam_id.replace('"', ''), next_run_time=next_run.strftime("%X"), next_run_date=next_run.strftime("%d.%m.%Y"),
                            mam_stats=mam_stats, table_headers=TORRENT_TABLE_HEADERS,
                            search_bar_formats=search_bar_formats) # covers_enabled=COVERS_ENABLED


@mam_api.route('/search_mam', methods=["GET", "POST"])
@login_required
def get_mam_search_results():
    if request.method == 'GET':
        return redirect(url_for('mam_api.render_mam_search_page'))

    elif request.method == 'POST':
        from flask_login import current_user
        if not get_mam_id() and current_user.role == 'admin':
            from flask import flash
            flash('Please set your MAM_ID to use MAM features.', 'warning')
            return redirect(url_for('settings.render_settings'))
        
        # Extract format toggles
        get_ebooks = request.form.get('ebook_toggle', False, type=bool)
        get_audiobooks = request.form.get('audiobook_toggle', False, type=bool)
        get_musicology = request.form.get('musicology_toggle', False, type=bool)
        get_radio = request.form.get('radio_toggle', False, type=bool)

        # If none are selected, use search_bar_formats setting as default
        if not any([get_ebooks, get_audiobooks, get_musicology, get_radio]):
            app_settings = SettingsDB().get_settings("app")
            search_bar_formats = app_settings.get("search_bar_formats", ["Ebooks"])
            # Convert setting format names to boolean flags
            get_ebooks = "Ebooks" in search_bar_formats
            get_audiobooks = "Audiobooks" in search_bar_formats
            get_musicology = "Musicology" in search_bar_formats
            get_radio = "Radio" in search_bar_formats
            # Ensure at least one format is selected
            if not any([get_ebooks, get_audiobooks, get_musicology, get_radio]):
                get_ebooks = True

        # Extract search query
        search_query = request.form.get('search_query', None)
        if search_query == None:
            search_query = request.form.get('search_query_navbar')

        # Build formats list
        formats = []
        if get_ebooks:
            formats.append("ebooks")
        if get_audiobooks:
            formats.append("audiobooks")
        if get_musicology:
            formats.append("musicology")
        if get_radio:
            formats.append("radio")
        
        # Extract advanced search parameters
        sort_type = request.form.get('sort_type', 'default')
        search_scope = request.form.get('search_scope', 'both')
        search_filter = request.form.get('search_filter', 'all')
        fetch_all = request.form.get('fetch_all', 'false') == 'true'  # Convert string to bool

        return redirect(url_for('mam_api.render_mam_search_results', 
                                search_query=search_query, 
                                formats=formats,
                                sort_type=sort_type,
                                search_scope=search_scope,
                                search_filter=search_filter,
                                fetch_all=fetch_all))

@mam_api.route('/mam_results/<search_query>')
@login_required
def render_mam_search_results(search_query):
    # Extract query parameters for advanced search
    sort_type = request.args.get('sort_type', 'default')
    search_scope = request.args.get('search_scope', 'both')
    search_filter = request.args.get('search_filter', 'all')
    fetch_all = request.args.get('fetch_all', 'false') == 'true'
    page = request.args.get('page', 1, type=int)
    
    # Extract formats from query params (Flask getlist for multiple values)
    formats = request.args.getlist('formats')
    if not formats:
        # If no formats in URL, use search_bar_formats setting as fallback
        app_settings = SettingsDB().get_settings("app")
        search_bar_formats = app_settings.get("search_bar_formats", ["Ebooks"])
        # Convert setting format names to lowercase for formats list
        formats = [f.lower() for f in search_bar_formats]
    
    # Perform search with parameters
    results = mam_torrent_search(search_query, formats, page=page, fetch_all=fetch_all,
                                 sort_type=sort_type, search_scope=search_scope, 
                                 search_filter=search_filter)
    
    # Handle search errors
    if results == "ERROR":
        flash("Failed to connect to MAM. This could be due to session expiry, rate limiting, or network issues. Please try again or check your MAM cookies.", "error")
        results = {"data": [], "found": 0, "total": 0}
    elif results == "NO RESULTS FOUND":
        results = {"data": [], "found": 0, "total": 0}
    
    next_run, mam_stats = get_top_banner_info()
    current_mam_id = get_mam_id() or ""
    
    # Get download client settings for frontend
    download_settings = SettingsDB().get_settings("download_client")
    downloads_enabled = download_settings.get("downloads_enabled", False)
    client_type = download_settings.get("client_type", "qBittorrent")
    
    # Get search_bar_formats setting for checkbox state
    app_settings = SettingsDB().get_settings("app")
    search_bar_formats = app_settings.get("search_bar_formats", ["Ebooks"])
    
    # Pass search parameters to template for maintaining state
    return render_template('torrent_search.html', 
                          page_title="MAM Advanced Search", 
                          welcome_message=get_random_welcome_message(),
                          mam_id=current_mam_id.replace('"', ''), 
                          next_run_time=next_run.strftime("%X"),
                          next_run_date=next_run.strftime("%d.%m.%Y"), 
                          mam_stats=mam_stats, 
                          table_headers=TORRENT_TABLE_HEADERS,
                          results=results,
                          search_query=search_query,
                          sort_type=sort_type,
                          search_scope=search_scope,
                          search_filter=search_filter,
                          current_page=page,
                          downloads_enabled=downloads_enabled,
                          client_type=client_type,
                          search_bar_formats=search_bar_formats) # covers_enabled=COVERS_ENABLED,

@mam_api.route('/thumbnail')
@login_required
def get_thumbnail_api():
    image_url = request.args.get('image_url')
    filename = get_thumbnail(image_url)
    return jsonify({
        'thumbnail_url': url_for('mam_api.display_thumbnail', filename=filename)
    })

@mam_api.route('/thumbnails/<filename>')
@login_required
def display_thumbnail(filename):
    if filename == PLACEHOLDER_COVER_FILENAME:
        return send_from_directory(PLACEHOLDER_COVER_DIR, PLACEHOLDER_COVER_FILENAME)
    else:
        return send_from_directory(THUMBNAIL_CACHE_DIR, filename)

#----------------------------------------------------------------------------#
# TESTING
#----------------------------------------------------------------------------#
def main():
    get_user_data()
    # Try to get results from MaM for query
    # try:
    query = "madeline miller"
    formats = ["ebooks"]
    results = mam_torrent_search(query, formats)
    # except Exception as e:
    #     logger.exception(f'The following error occurred when grabbing torrents for "{query}":\n{e}')
    
if __name__ == "__main__":
    main()