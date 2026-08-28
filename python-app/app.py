# =============================================================================
# Flask application — Russian maritime security data entry
# Python 3.8 compatible
# =============================================================================

from __future__ import annotations

import json
import io
import os
from typing import Any, Dict, Tuple

from flask import (
    Flask,
    jsonify,
    request,
    render_template,
    Response,
)
from flask_cors import CORS

import storage
from schema import SCHEMA_SECTIONS, get_section_groups
import db_connection


def create_app() -> Flask:
    """Flask application factory."""
    app = Flask(
        __name__,
        template_folder='templates',
        static_folder='static',
        static_url_path='/static',
    )
    app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024

    CORS(app)

    # ------------------------------------------------------------------
    # Main page
    # ------------------------------------------------------------------
    @app.route('/')
    def index() -> str:
        return render_template('index.html')

    # ------------------------------------------------------------------
    # API: Data
    # ------------------------------------------------------------------
    @app.route('/api/data', methods=['GET'])
    def api_get_data() -> Tuple[Response, int]:
        data = storage.load_current_data()
        return jsonify(data), 200

    @app.route('/api/data', methods=['POST'])
    def api_save_data() -> Tuple[Response, int]:
        body = request.get_json(silent=True)
        if not body or 'data' not in body:
            return jsonify({'error': 'Требуется поле \'data\' в теле запроса'}), 400

        data = body['data']
        if not isinstance(data, dict):
            return jsonify({'error': 'Поле \'data\' должно быть объектом'}), 400

        author = body.get('author', {})
        author_name = author.get('name', '') if isinstance(author, dict) else ''
        author_role = author.get('role', '') if isinstance(author, dict) else ''

        version_info = storage.save_data(data, author_name, author_role)

        return jsonify({
            'version': version_info['version'],
            'timestamp': version_info['timestamp'],
            'changed_sections': version_info['changed_sections'],
        }), 200

    # ------------------------------------------------------------------
    # API: Versions
    # ------------------------------------------------------------------
    @app.route('/api/versions', methods=['GET'])
    def api_get_versions() -> Tuple[Response, int]:
        versions = storage.get_versions()
        clean_versions = []
        for v in versions:
            clean_versions.append({
                'id': v['id'],
                'timestamp': v['timestamp'],
                'author_name': v['author_name'],
                'author_role': v['author_role'],
                'changed_sections': v['changed_sections'],
                'version_label': v['version_label'],
                'version': v['version'],
            })
        return jsonify(clean_versions), 200

    @app.route('/api/versions/<version_id>', methods=['GET'])
    def api_get_version(version_id: str) -> Tuple[Response, int]:
        data = storage.load_version_data(version_id)
        if data is None:
            return jsonify({'error': 'Версия не найдена'}), 404
        return jsonify(data), 200

    # ------------------------------------------------------------------
    # API: Import
    # ------------------------------------------------------------------
    @app.route('/api/import', methods=['POST'])
    def api_import() -> Tuple[Response, int]:
        if 'file' not in request.files:
            return jsonify({'error': 'Файл не найден в запросе'}), 400
        file = request.files['file']
        if file.filename == '':
            return jsonify({'error': 'Файл не выбран'}), 400
        try:
            file_content = file.read().decode('utf-8')
            data = json.loads(file_content)
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            return jsonify({'error': 'Неверный формат JSON: {}'.format(str(e))}), 400
        if not isinstance(data, dict):
            return jsonify({'error': 'JSON файл должен содержать объект'}), 400
        author_name = request.form.get('author_name', '')
        author_role = request.form.get('author_role', '')
        version_info = storage.import_data(data, author_name, author_role)
        return jsonify({
            'version': version_info['version'],
            'timestamp': version_info['timestamp'],
            'changed_sections': version_info['changed_sections'],
        }), 200

    # ------------------------------------------------------------------
    # API: Reset
    # ------------------------------------------------------------------
    @app.route('/api/reset', methods=['POST'])
    def api_reset() -> Tuple[Response, int]:
        version_info = storage.reset_to_seed()
        return jsonify({
            'version': version_info['version'],
            'timestamp': version_info['timestamp'],
            'changed_sections': version_info['changed_sections'],
        }), 200

    # ------------------------------------------------------------------
    # API: Export
    # ------------------------------------------------------------------
    @app.route('/api/export', methods=['GET'])
    def api_export() -> Response:
        json_str = storage.export_json()
        buf = io.BytesIO(json_str.encode('utf-8'))
        return Response(
            buf,
            mimetype='application/json',
            headers={'Content-Disposition': 'attachment; filename=maritime_security_data.json'},
        )

    # ------------------------------------------------------------------
    # API: Schema
    # ------------------------------------------------------------------
    @app.route('/api/schema', methods=['GET'])
    def api_get_schema() -> Tuple[Response, int]:
        groups = get_section_groups()
        return jsonify({'sections': SCHEMA_SECTIONS, 'groups': groups}), 200

    # ------------------------------------------------------------------
    # API: Autocomplete from PostgreSQL + Apache AGE
    # ------------------------------------------------------------------
    @app.route('/api/autocomplete', methods=['POST'])
    def api_autocomplete() -> Tuple[Response, int]:
        """Read-only autocomplete from PostgreSQL + Apache AGE graph DB.

        Request body:
            {
                "field_key": "sti_inn",
                "value": "1234567890",
                "section": "sti",
                "limit": 10
            }

        The backend validates the input using the same 20 validation rules
        as the frontend. If validation fails, no DB query is executed.

        Returns:
            {
                "results": [{field_key: value, ...}, ...],
                "source": "db" | "local" | "none" | "error",
                "validation_status": "ok" | "invalid" | "empty",
                "validation_hint": "...",
                "field_key": "sti_inn",
                "error": null | "..."
            }
        """
        body = request.get_json(silent=True)
        if not body or 'field_key' not in body or 'value' not in body:
            return jsonify({'error': 'Требуются поля field_key и value'}), 400

        field_key = str(body['field_key']).strip()
        value = str(body['value'])
        section = str(body.get('section', ''))
        limit = int(body.get('limit', 10))
        limit = max(1, min(limit, 50))

        if not field_key:
            return jsonify({'error': 'field_key не может быть пустым'}), 400

        # Try DB first, fall back to local dictionary
        result = db_connection.get_autocomplete_results(
            field_key=field_key,
            value=value,
            section_key=section,
            limit=limit,
        )

        # If DB is unavailable, try local fallback
        if result.get('source') in ('none', 'error'):
            local_result = db_connection.get_local_autocomplete(
                field_key=field_key,
                value=value,
                limit=limit,
            )
            if local_result.get('results'):
                local_result['fallback_from'] = 'db_unavailable'
                return jsonify(local_result), 200

        return jsonify(result), 200

    # ------------------------------------------------------------------
    # API: DB Status
    # ------------------------------------------------------------------
    @app.route('/api/db-status', methods=['GET'])
    def api_db_status() -> Tuple[Response, int]:
        """Return database connection status."""
        status = db_connection.get_db_status()
        return jsonify(status), 200

    # ------------------------------------------------------------------
    # API: Autocomplete field mappings
    # ------------------------------------------------------------------
    @app.route('/api/autocomplete/fields', methods=['GET'])
    def api_autocomplete_fields() -> Tuple[Response, int]:
        """Return list of fields that support DB autocomplete."""
        mappings = db_connection.FIELD_GRAPH_MAPPINGS
        fields_info = []
        for field_key, mapping in mappings.items():
            min_len = db_connection.get_min_input_length(field_key)
            val_hint = db_connection.get_validation_hint(field_key)
            fields_info.append({
                'field_key': field_key,
                'node_label': mapping['node_label'],
                'match_property': mapping['match_property'],
                'match_type': mapping.get('match_type', 'exact'),
                'return_properties': list(mapping['return_properties'].keys()),
                'min_input_length': min_len,
                'validation_hint': val_hint,
            })
        return jsonify({'fields': fields_info}), 200

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------
    @app.errorhandler(404)
    def not_found(e: Any) -> Tuple[Response, int]:
        return jsonify({'error': 'Не найдено'}), 404

    @app.errorhandler(500)
    def internal_error(e: Any) -> Tuple[Response, int]:
        return jsonify({'error': 'Внутренняя ошибка сервера'}), 500

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(host='0.0.0.0', port=5000, debug=True)
