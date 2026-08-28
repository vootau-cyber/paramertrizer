# =============================================================================
# PostgreSQL 15 + Apache AGE database connection module
# Read-only access for autocompletion from graph database
# Python 3.8 compatible
# =============================================================================
#
# This module provides:
#   1. All 20 validation rules (mirrored from frontend VALIDATION_RULES)
#   2. PostgreSQL connection via psycopg2
#   3. Apache AGE Cypher query execution
#   4. Field-to-graph-node mapping for autocomplete
#   5. Autocomplete lookup with validation gate
#
# Usage:
#   from db_connection import get_autocomplete_results, validate_field_value
#

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# =============================================================================
# 1. VALIDATION RULES (20 rules — exact mirror of frontend VALIDATION_RULES)
# =============================================================================
#
# Each rule has:
#   key_pattern  — regex to match field keys
#   test         — regex for format validation (None for special types)
#   hint         — human-readable format hint (Russian)
#   is_lat       — latitude  -90..+90
#   is_lon       — longitude -180..+180
#   min_len      — minimum string length
#

VALIDATION_RULES = [
    {
        'key_pattern': r'(?:^|_)ip_ogrn$',
        'test': r'^\d{15}$',
        'hint': '15 цифр (ОГРНИП)',
    },
    {
        'key_pattern': r'ogrn$',
        'test': r'^\d{13}$',
        'hint': '13 цифр (ОГРН)',
    },
    {
        'key_pattern': r'(?:^|_)ip_inn$',
        'test': r'^\d{12}$',
        'hint': '12 цифр (ИНН ИП/физлица)',
    },
    {
        'key_pattern': r'person_inn$',
        'test': r'^\d{12}$',
        'hint': '12 цифр (ИНН физлица)',
    },
    {
        'key_pattern': r'inn$',
        'test': r'^\d{10}(\d{2})?$',
        'hint': '10 или 12 цифр (ИНН юрлица/физлица)',
    },
    {
        'key_pattern': r'kpp$',
        'test': r'^\d{9}$',
        'hint': '9 цифр (КПП)',
    },
    {
        'key_pattern': r'okpo$',
        'test': r'^\d{8,10}$',
        'hint': '8 или 10 цифр (ОКПО)',
    },
    {
        'key_pattern': r'snils',
        'test': r'^\d{11}$',
        'hint': '11 цифр (СНИЛС)',
    },
    {
        'key_pattern': r'(?:bik|bic)$',
        'test': r'^\d{9}$',
        'hint': '9 цифр (БИК)',
        'is_regex_icase': True,
    },
    {
        'key_pattern': r'(?:^|_)rs$',
        'test': r'^\d{20}$',
        'hint': '20 цифр (расчётный счёт)',
    },
    {
        'key_pattern': r'(?:^|_)ks$',
        'test': r'^\d{20}$',
        'hint': '20 цифр (корр. счёт)',
    },
    {
        'key_pattern': r'email$',
        'test': r'^[^\s@]+@[^\s@]+\.[^\s@]{2,}$',
        'hint': 'example@domain.com',
    },
    {
        'key_pattern': r'fax$',
        'test': r'^[\d\s\-\+\(\)]{7,25}$',
        'hint': '+7 (XXX) XXX-XX-XX',
    },
    {
        'key_pattern': r'phone$',
        'test': r'^[\d\s\-\+\(\)]{7,25}$',
        'hint': '+7 (XXX) XXX-XX-XX',
    },
    {
        'key_pattern': r'(?:^|_)imo$',
        'test': r'^\d{7}$',
        'hint': '7 цифр (IMO номер судна)',
    },
    {
        'key_pattern': r'mmsi$',
        'test': r'^\d{9}$',
        'hint': '9 цифр (MMSI)',
    },
    {
        'key_pattern': r'call_sign$',
        'test': r'^[A-Za-z0-9\-]{3,10}$',
        'hint': 'Буквенно-цифровой позывной (3–10 символов)',
    },
    {
        'key_pattern': r'(?:_lat|latitude)$',
        'test': None,
        'hint': '-90.000000 … +90.000000 (широта)',
        'is_lat': True,
    },
    {
        'key_pattern': r'(?:_lon|longitude)$',
        'test': None,
        'hint': '-180.000000 … +180.000000 (долгота)',
        'is_lon': True,
    },
    {
        'key_pattern': r'reg_num$',
        'test': None,
        'hint': 'Не менее 3 символов',
        'min_len': 3,
    },
]

# Pre-compile regex patterns for performance
_COMPILED_RULES = []
for _rule in VALIDATION_RULES:
    flags = re.IGNORECASE if _rule.get('is_regex_icase') else 0
    _COMPILED_RULES.append({
        'key_pattern': re.compile(_rule['key_pattern'], flags),
        'test': re.compile(_rule['test']) if _rule.get('test') else None,
        'hint': _rule['hint'],
        'is_lat': _rule.get('is_lat', False),
        'is_lon': _rule.get('is_lon', False),
        'min_len': _rule.get('min_len'),
    })


def validate_field_value(key: str, value: Any, field_type: str = 'text') -> str:
    """Validate a field value using the same 20 rules as frontend.

    Returns:
        'empty'   — value is empty
        'invalid' — value fails validation
        'ok'      — value is valid
    """
    if value is None or (isinstance(value, str) and value.strip() == ''):
        return 'empty'

    # Type-based validation
    if field_type == 'number':
        try:
            if not isinstance(float(value), float) or float(value) != float(value):
                return 'invalid'
        except (ValueError, TypeError):
            return 'invalid'

    if field_type == 'date':
        s = str(value).strip()
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', s):
            return 'invalid'
        parts = s.split('-')
        try:
            y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
            if not (1 <= m <= 12 and 1 <= d <= 31 and y >= 1900):
                return 'invalid'
        except (ValueError, IndexError):
            return 'invalid'

    str_val = str(value).strip()

    for rule in _COMPILED_RULES:
        if not rule['key_pattern'].search(key):
            continue

        if rule['is_lat']:
            try:
                n = float(str_val)
                if n < -90 or n > 90:
                    return 'invalid'
            except (ValueError, TypeError):
                return 'invalid'
            continue

        if rule['is_lon']:
            try:
                n = float(str_val)
                if n < -180 or n > 180:
                    return 'invalid'
            except (ValueError, TypeError):
                return 'invalid'
            continue

        if rule['min_len'] is not None:
            if len(str_val) < rule['min_len']:
                return 'invalid'
            continue

        if rule['test'] and not rule['test'].match(str_val):
            return 'invalid'

    return 'ok'


def get_validation_hint(key: str) -> str:
    """Return the human-readable validation hint for a field key."""
    for rule in _COMPILED_RULES:
        if rule['key_pattern'].search(key):
            return rule['hint']
    return ''


def get_min_input_length(key: str) -> int:
    """Return the minimum number of characters before autocomplete should fire.

    This prevents premature DB queries for fields like INN that need exact length.
    Returns 0 for text fields that can autocomplete on any input.
    """
    for rule in _COMPILED_RULES:
        if rule['key_pattern'].search(key):
            if rule['test']:
                m = re.search(r'\\d\{(\d+)', rule['test'].pattern)
                if m:
                    return int(m.group(1))
            if rule['min_len']:
                return rule['min_len']
            return 1
    return 3


# =============================================================================
# 2. FIELD → GRAPH NODE MAPPING
# =============================================================================
#
# Maps application field keys to graph database query parameters.
# Each entry defines:
#   - node_label:    Apache AGE node label (e.g., 'Organization')
#   - match_property: which node property to match against
#   - return_properties: map of {app_field_key: graph_property_name}
#   - match_type: 'exact' | 'prefix' | 'contains'
#

FIELD_GRAPH_MAPPINGS = {
    # ---- СТИ (Организация) ----
    'sti_inn': {
        'node_label': 'Organization',
        'match_property': 'inn',
        'match_type': 'exact',
        'return_properties': {
            'sti_full_name': 'full_name',
            'sti_short_name': 'short_name',
            'sti_legal_address': 'legal_address',
            'sti_postal_address': 'postal_address',
            'sti_phone': 'phone',
            'sti_email': 'email',
            'sti_website': 'website',
            'sti_ogrn': 'ogrn',
            'sti_inn': 'inn',
            'sti_kpp': 'kpp',
            'sti_okpo': 'okpo',
            'sti_egrl_date': 'egrl_date',
            'sti_head_fio': 'head_fio',
            'sti_head_position': 'head_position',
            'sti_person_fio': 'person_fio',
            'sti_person_address': 'person_address',
            'sti_person_inn': 'person_inn',
        },
    },
    'sti_ogrn': {
        'node_label': 'Organization',
        'match_property': 'ogrn',
        'match_type': 'exact',
        'return_properties': {
            'sti_full_name': 'full_name',
            'sti_short_name': 'short_name',
            'sti_legal_address': 'legal_address',
            'sti_postal_address': 'postal_address',
            'sti_phone': 'phone',
            'sti_email': 'email',
            'sti_website': 'website',
            'sti_ogrn': 'ogrn',
            'sti_inn': 'inn',
            'sti_kpp': 'kpp',
            'sti_okpo': 'okpo',
            'sti_egrl_date': 'egrl_date',
            'sti_head_fio': 'head_fio',
            'sti_head_position': 'head_position',
            'sti_person_fio': 'person_fio',
            'sti_person_address': 'person_address',
            'sti_person_inn': 'person_inn',
        },
    },
    'sti_full_name': {
        'node_label': 'Organization',
        'match_property': 'full_name',
        'match_type': 'contains',
        'return_properties': {
            'sti_full_name': 'full_name',
            'sti_short_name': 'short_name',
            'sti_legal_address': 'legal_address',
            'sti_postal_address': 'postal_address',
            'sti_phone': 'phone',
            'sti_email': 'email',
            'sti_website': 'website',
            'sti_ogrn': 'ogrn',
            'sti_inn': 'inn',
            'sti_kpp': 'kpp',
            'sti_okpo': 'okpo',
            'sti_egrl_date': 'egrl_date',
            'sti_head_fio': 'head_fio',
            'sti_head_position': 'head_position',
            'sti_person_fio': 'person_fio',
            'sti_person_address': 'person_address',
            'sti_person_inn': 'person_inn',
        },
    },
    # ---- ИП ----
    'sti_ip_inn': {
        'node_label': 'IndividualEntrepreneur',
        'match_property': 'inn',
        'match_type': 'exact',
        'return_properties': {
            'sti_ip_fio': 'fio',
            'sti_ip_address': 'address',
            'sti_ip_inn': 'inn',
            'sti_ip_ogrnip': 'ogrnip',
        },
    },
    'sti_ip_ogrnip': {
        'node_label': 'IndividualEntrepreneur',
        'match_property': 'ogrnip',
        'match_type': 'exact',
        'return_properties': {
            'sti_ip_fio': 'fio',
            'sti_ip_address': 'address',
            'sti_ip_inn': 'inn',
            'sti_ip_ogrnip': 'ogrnip',
        },
    },
    # ---- ОТИ ----
    'oti_inn': {
        'node_label': 'Object',
        'match_property': 'inn',
        'match_type': 'exact',
        'return_properties': {
            'oti_name': 'name',
            'oti_type': 'type',
            'oti_address': 'address',
            'oti_inn': 'inn',
            'oti_ogrn': 'ogrn',
            'oti_kpp': 'kpp',
            'oti_register_num': 'register_num',
            'oti_register_date': 'register_date',
            'oti_lat': 'latitude',
            'oti_lon': 'longitude',
        },
    },
    # ---- Лица (Persons) ----
    'persons_fio': {
        'node_label': 'Person',
        'match_property': 'fio',
        'match_type': 'contains',
        'return_properties': {
            'persons_fio': 'fio',
            'persons_position': 'position',
            'persons_phone': 'phone',
            'persons_email': 'email',
            'persons_inn': 'inn',
            'persons_snils': 'snils',
            'persons_address': 'address',
        },
    },
    'persons_inn': {
        'node_label': 'Person',
        'match_property': 'inn',
        'match_type': 'exact',
        'return_properties': {
            'persons_fio': 'fio',
            'persons_position': 'position',
            'persons_phone': 'phone',
            'persons_email': 'email',
            'persons_inn': 'inn',
            'persons_snils': 'snils',
            'persons_address': 'address',
        },
    },
    # ---- Суда (Vessels) ----
    'vessel_imo': {
        'node_label': 'Vessel',
        'match_property': 'imo',
        'match_type': 'exact',
        'return_properties': {
            'vessel_name': 'name',
            'vessel_imo': 'imo',
            'vessel_mmsi': 'mmsi',
            'vessel_call_sign': 'call_sign',
            'vessel_flag': 'flag',
            'vessel_type': 'type',
            'vessel_year_built': 'year_built',
            'vessel_gross_tonnage': 'gross_tonnage',
            'vessel_length': 'length',
        },
    },
    'vessel_mmsi': {
        'node_label': 'Vessel',
        'match_property': 'mmsi',
        'match_type': 'exact',
        'return_properties': {
            'vessel_name': 'name',
            'vessel_imo': 'imo',
            'vessel_mmsi': 'mmsi',
            'vessel_call_sign': 'call_sign',
            'vessel_flag': 'flag',
            'vessel_type': 'type',
            'vessel_year_built': 'year_built',
            'vessel_gross_tonnage': 'gross_tonnage',
            'vessel_length': 'length',
        },
    },
    'vessel_name': {
        'node_label': 'Vessel',
        'match_property': 'name',
        'match_type': 'contains',
        'return_properties': {
            'vessel_name': 'name',
            'vessel_imo': 'imo',
            'vessel_mmsi': 'mmsi',
            'vessel_call_sign': 'call_sign',
            'vessel_flag': 'flag',
            'vessel_type': 'type',
            'vessel_year_built': 'year_built',
            'vessel_gross_tonnage': 'gross_tonnage',
            'vessel_length': 'length',
        },
    },
}


# =============================================================================
# 3. POSTGRESQL CONNECTION
# =============================================================================

_connection = None  # type: Optional[Any]


def _get_connection_config() -> Dict[str, Any]:
    """Read DB connection config from environment variables."""
    return {
        'host': os.environ.get('DB_HOST', 'localhost'),
        'port': int(os.environ.get('DB_PORT', '5432')),
        'database': os.environ.get('DB_NAME', 'maritime_security'),
        'user': os.environ.get('DB_USER', 'postgres'),
        'password': os.environ.get('DB_PASSWORD', ''),
    }


def _get_connection():
    """Get or create a database connection.

    Uses a simple lazy-init singleton pattern.
    """
    global _connection

    if _connection is not None:
        try:
            _connection.cursor().execute('SELECT 1')
            return _connection
        except Exception:
            _connection = None

    try:
        import psycopg2
    except ImportError:
        logger.error('psycopg2 is not installed.')
        return None

    config = _get_connection_config()
    try:
        _connection = psycopg2.connect(
            host=config['host'],
            port=config['port'],
            dbname=config['database'],
            user=config['user'],
            password=config['password'],
            connect_timeout=5,
        )
        _connection.autocommit = True
        logger.info('Connected to PostgreSQL %s:%s/%s',
                     config['host'], config['port'], config['database'])
        return _connection
    except Exception as e:
        logger.error('Failed to connect to PostgreSQL: %s', str(e))
        return None


def is_db_available() -> bool:
    """Check if the database connection is available."""
    conn = _get_connection()
    if conn is None:
        return False
    try:
        cur = conn.cursor()
        cur.execute('SELECT 1')
        cur.close()
        return True
    except Exception:
        return False


def _ensure_age_loaded(conn) -> bool:
    """Ensure Apache AGE extension is loaded."""
    try:
        cur = conn.cursor()
        cur.execute('SELECT extname FROM pg_extension WHERE extname = %s', ('age',))
        if cur.fetchone() is None:
            logger.warning('Apache AGE extension is not installed')
            return False
        cur.close()
        return True
    except Exception as e:
        logger.error('Error checking AGE extension: %s', str(e))
        return False


# =============================================================================
# 4. AUTOCOMPLETE QUERY BUILDER (Apache AGE Cypher)
# =============================================================================

AGE_GRAPH_NAME = os.environ.get('AGE_GRAPH_NAME', 'maritime_graph')


def _build_cypher_query(
    node_label: str,
    match_property: str,
    value: str,
    match_type: str,
    return_properties: Dict[str, str],
    limit: int = 10,
) -> Tuple[str, list, list]:
    """Build a Cypher query for Apache AGE.

    Returns:
        (sql_query, params, return_keys)
    """
    safe_value = value.replace("'", "''")

    if match_type == 'exact':
        match_clause = "(n:{label} {{{prop}: '{val}'}})".format(
            label=node_label, prop=match_property, val=safe_value
        )
    elif match_type == 'prefix':
        match_clause = "(n:{label} WHERE n.{prop} STARTS WITH '{val}')".format(
            label=node_label, prop=match_property, val=safe_value
        )
    else:
        match_clause = "(n:{label} WHERE n.{prop} CONTAINS '{val}')".format(
            label=node_label, prop=match_property, val=safe_value
        )

    prop_exprs = []
    return_keys = []
    for app_key, graph_prop in return_properties.items():
        return_keys.append(app_key)
        if re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*$', graph_prop):
            prop_exprs.append('n.{}'.format(graph_prop))

    return_clause = ', '.join(prop_exprs) if prop_exprs else 'n'

    cypher = (
        "MATCH {match} "
        "WHERE n.is_current_version = true "
        "RETURN {ret} LIMIT {lim}"
    ).format(match=match_clause, ret=return_clause, lim=limit).strip()

    col_defs = ', '.join('{} text'.format(k) for k in return_keys)
    sql = "SELECT * FROM cypher(%s, %s) AS ({cols})".format(cols=col_defs)
    params = [AGE_GRAPH_NAME, cypher]

    return sql, params, return_keys


# =============================================================================
# 5. AUTOCOMPLETE LOOKUP (main entry point)
# =============================================================================

def get_autocomplete_results(
    field_key: str,
    value: str,
    section_key: str = '',
    limit: int = 10,
) -> Dict[str, Any]:
    """Look up autocomplete results from PostgreSQL + Apache AGE.

    Steps:
        1. Validate the input using the 20 validation rules
        2. Check if the field has a graph mapping
        3. Build and execute Cypher query
        4. Map results back to application field keys

    Returns dict with results, source, validation_status, etc.
    """
    result = {
        'results': [],
        'source': 'db',
        'validation_status': 'ok',
        'validation_hint': '',
        'field_key': field_key,
        'error': None,
    }

    # --- Step 1: Validate input ---
    val_status = validate_field_value(field_key, value)
    val_hint = get_validation_hint(field_key)
    result['validation_status'] = val_status
    result['validation_hint'] = val_hint

    if val_status == 'empty':
        return result

    if val_status == 'invalid':
        result['error'] = 'Неверный формат: ' + val_hint if val_hint else 'Неверный формат'
        return result

    # --- Step 2: Check if field has a graph mapping ---
    mapping = FIELD_GRAPH_MAPPINGS.get(field_key)
    if not mapping:
        return result

    # --- Step 3: Check minimum input length ---
    min_len = get_min_input_length(field_key)
    if len(value.strip()) < min_len:
        return result

    # --- Step 4: Connect to DB and execute query ---
    conn = _get_connection()
    if conn is None:
        result['error'] = 'База данных недоступна.'
        result['source'] = 'none'
        return result

    if not _ensure_age_loaded(conn):
        result['error'] = 'Apache AGE расширение не установлено.'
        result['source'] = 'none'
        return result

    try:
        sql, params, return_keys = _build_cypher_query(
            node_label=mapping['node_label'],
            match_property=mapping['match_property'],
            value=value.strip(),
            match_type=mapping.get('match_type', 'exact'),
            return_properties=mapping['return_properties'],
            limit=limit,
        )

        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        col_names = [desc[0] for desc in cur.description] if cur.description else []
        cur.close()

        results = []
        for row in rows:
            record = {}
            for i, col_name in enumerate(col_names):
                val = row[i]
                if val is None:
                    val = ''
                elif isinstance(val, (int, float)):
                    val = str(val)
                record[col_name] = val
            results.append(record)

        result['results'] = results
        logger.info('Autocomplete for %s=%s returned %d results',
                     field_key, value, len(results))

    except Exception as e:
        logger.error('Autocomplete query error for %s: %s', field_key, str(e))
        result['error'] = 'Ошибка запроса к БД: {}'.format(str(e))
        result['source'] = 'error'

    return result


# =============================================================================
# 6. DB STATUS
# =============================================================================

def get_db_status() -> Dict[str, Any]:
    """Return database connection status and metadata."""
    conn = _get_connection()
    if conn is None:
        return {
            'available': False,
            'error': 'Не удалось подключиться к PostgreSQL',
            'config': {
                'host': _get_connection_config()['host'],
                'port': _get_connection_config()['port'],
                'database': _get_connection_config()['database'],
                'user': _get_connection_config()['user'],
            },
        }

    age_ok = _ensure_age_loaded(conn)
    return {
        'available': True,
        'age_loaded': age_ok,
        'graph_name': AGE_GRAPH_NAME,
        'config': {
            'host': _get_connection_config()['host'],
            'port': _get_connection_config()['port'],
            'database': _get_connection_config()['database'],
            'user': _get_connection_config()['user'],
        },
    }


# =============================================================================
# 7. FALLBACK: LOCAL DICTIONARY AUTOCOMPLETE
# =============================================================================

_local_dictionary = None


def _load_local_dictionary() -> Dict[str, list]:
    """Load local fallback dictionary from seed directory."""
    global _local_dictionary
    if _local_dictionary is not None:
        return _local_dictionary

    _local_dictionary = {}
    seed_dir = os.path.join(os.path.dirname(__file__), 'seed')
    if not os.path.isdir(seed_dir):
        return _local_dictionary

    for fname in os.listdir(seed_dir):
        if not fname.endswith('.json'):
            continue
        fpath = os.path.join(seed_dir, fname)
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                _local_dictionary.update(data)
            elif isinstance(data, list):
                key = fname.replace('.json', '')
                _local_dictionary[key] = data
        except Exception as e:
            logger.warning('Failed to load seed dict %s: %s', fname, str(e))

    return _local_dictionary


def get_local_autocomplete(
    field_key: str,
    value: str,
    limit: int = 10,
) -> Dict[str, Any]:
    """Fallback autocomplete from local JSON files when DB is unavailable."""
    result = {
        'results': [],
        'source': 'local',
        'validation_status': 'ok',
        'validation_hint': '',
        'field_key': field_key,
        'error': None,
    }

    val_status = validate_field_value(field_key, value)
    val_hint = get_validation_hint(field_key)
    result['validation_status'] = val_status
    result['validation_hint'] = val_hint

    if val_status != 'ok':
        return result

    mapping = FIELD_GRAPH_MAPPINGS.get(field_key)
    if not mapping:
        return result

    local_dict = _load_local_dictionary()
    node_label = mapping['node_label']
    records = local_dict.get(node_label, [])
    if not isinstance(records, list):
        records = []

    match_prop = mapping['match_property']
    match_type = mapping.get('match_type', 'exact')
    val_lower = value.strip().lower()

    matched = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        rec_val = str(rec.get(match_prop, ''))
        if match_type == 'exact' and rec_val == val_lower:
            matched.append(rec)
        elif match_type == 'prefix' and rec_val.lower().startswith(val_lower):
            matched.append(rec)
        elif match_type == 'contains' and val_lower in rec_val.lower():
            matched.append(rec)

    return_props = mapping['return_properties']
    results = []
    for rec in matched[:limit]:
        row = {}
        for app_key, graph_prop in return_props.items():
            v = rec.get(graph_prop, '')
            if v is None:
                v = ''
            row[app_key] = str(v)
        results.append(row)

    result['results'] = results
    return result
