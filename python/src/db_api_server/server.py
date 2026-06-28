
# -*- coding: utf-8 -*-

"""server: db-api."""

from __future__ import absolute_import

__version__ = '1.0.6'

import base64
import decimal
import json
from datetime import datetime

import flask.json
from flask import Flask
from flask import request
from flask import jsonify
from flask import send_file
from werkzeug.exceptions import HTTPException
from flask_cors import CORS
from io import BytesIO

import mysql.connector

try:
    from .google_directory import create_client_from_env
    GOOGLE_AVAILABLE = True
except ImportError:
    GOOGLE_AVAILABLE = False
    create_client_from_env = None


class AppJSONEncoder(json.JSONEncoder):
    """app: json encoder."""

    def default(self, o):
        """default: self."""
        if isinstance(o, decimal.Decimal):
            # Convert decimal instance to string
            return str(o)

        if isinstance(o, bytes):
            # Convert bytes instance to string, json
            try:
                o = o.decode('utf-8')
                try:
                    o = json.loads(o)
                    return o
                except json.decoder.JSONDecodeError:
                    return str(o)

            except UnicodeDecodeError:
                return str(o)

        if isinstance(o, bytearray):
            # Convert bytearray instance to string
            o = o.decode('utf-8')
            return str(o)

        return super().default(o)


APP = Flask(__name__)
CORS(APP, support_credentials=True)

APP.json_encoder = AppJSONEncoder
APP.config['JSONIFY_PRETTYPRINT_REGULAR'] = True     # default False
APP.config['JSON_SORT_KEYS'] = False                 # default True
APP.config['JSONIFY_MIMETYPE'] = 'application/json'  # default 'application/json'


@APP.route("/", methods=['GET'])
def root():
    """GET: Show Status."""
    return jsonify(status=200, message="OK", version=__version__), 200


@APP.route("/api", methods=['GET'])
def show_databases():
    """GET: /api Show Databases."""
    sql = "SHOW DATABASES"
    rows = fetchall(sql)
    return jsonify(rows), 200


@APP.route("/api/<database>", methods=['GET'])
def show_tables(database=None):
    """GET: /api/<database> Show Database Tables."""
    database = request.view_args['database']
    sql = "SHOW TABLES FROM " + database
    rows = fetchall(sql)
    return jsonify(rows), 200


@APP.route("/api/<database>/<table>", methods=['GET'])
def get_many(database=None, table=None):
    """GET: /api/<database>/<table> Show Database Table fields."""
    # ?query=true List rows of table. fields=id,name&limit=2,5
    database = request.view_args['database']
    table = request.view_args['table']

    fields = request.args.get("fields", '*')
    limit = request.args.get("limit", None)

    if not request.query_string:
        sql = "SHOW FIELDS FROM " + database + "." + table
    else:
        sql = "SELECT " + fields + " FROM " + database + "." + table

    if limit:
        sql += " LIMIT " + limit

    rows = fetchall(sql)

    if rows:
        return jsonify(rows), 200

    return jsonify(status=404, message="Not Found"), 404


@APP.route("/api/<database>/<table>/<key>", methods=['GET'])
def get_one(database=None, table=None, key=None):
    """GET: /api/<database>/<table>:id."""
    # Retrieve a row by primary key. id?fields= fields=&column=
    database = request.view_args['database']
    table = request.view_args['table']
    key = request.view_args['key']

    fields = request.args.get("fields", '*')
    column = request.args.get("column", 'id')

    sql = "SELECT " + fields + " FROM " + database + "." + table
    sql += " WHERE " + column + "='" + key + "'"

    row = fetchone(sql)

    if row:
        return jsonify(row), 200

    return jsonify(status=404, message="Not Found"), 404

@APP.route("/api/<database>/rfid/users", methods=['GET'])
def get_rfid_users(database=None):
    """GET: /api/<database>/rfid/users -> list RFID-enrolled users.

    Returns all active/inactive users with RFID cards from users table.

    Response:
    - 200: [{"school_id": str, "rfid_uid": str, "user_type": str, ...}, ...]
    - 404: {status: 404, message: "Not Found"}
    """
    database = request.view_args['database']

    sql = (
        "SELECT school_id, rfid_uid, complete_name, user_type, is_active "
        "FROM " + database + ".users "
        "WHERE rfid_uid IS NOT NULL "
        "ORDER BY school_id"
    )

    rows = fetchall(sql)

    if rows:
        result = []
        for row in rows:
            result.append({
                "school_id": row[0],
                "rfid_uid": row[1],
                "complete_name": row[2],
                "user_type": row[3],
                "is_active": bool(row[4]),
            })
        return jsonify(result), 200

    return jsonify(status=404, message="Not Found"), 404


@APP.route("/api/<database>/rfid/<rfidUID>", methods=['GET'])
def get_user_by_rfid(database=None, rfidUID=None):
    """GET: /api/<database>/rfid/<rfidUID> -> user by RFID UID.

    Returns the normalized user record from users and profile tables.

    Response:
    - 200: {"school_id": str, "rfid_uid": str, "user_type": str, ...}
    - 404: {status: 404, message: "Not Found"}
    """
    database = request.view_args['database']
    rfidUID = request.view_args['rfidUID']

    sql = (
        "SELECT u.school_id, u.rfid_uid, u.complete_name, u.user_type, u.is_active, "
        "s.category, s.designation, b.grade_level, b.section, c.program, c.year_level "
        "FROM " + database + ".users u "
        "LEFT JOIN " + database + ".staff_profiles s ON u.school_id = s.school_id "
        "LEFT JOIN " + database + ".basic_ed_student_profiles b ON u.school_id = b.school_id "
        "LEFT JOIN " + database + ".college_student_profiles c ON u.school_id = c.school_id "
        "WHERE u.rfid_uid=%s LIMIT 1"
    )

    row = fetchone_params(sql, (rfidUID,))

    if row:
        return jsonify({
            "school_id": row[0],
            "rfid_uid": row[1],
            "complete_name": row[2],
            "user_type": row[3],
            "is_active": bool(row[4]),
            "staff_category": row[5],
            "designation": row[6],
            "grade_level": row[7],
            "section": row[8],
            "program": row[9],
            "year_level": row[10],
        }), 200

    return jsonify(status=404, message="Not Found"), 404


@APP.route("/api/<database>/google/sync", methods=['POST'])
def sync_google_users(database=None):
    """POST: /api/<database>/google/sync.
    
    Sync all Google Workspace users to database.
    
    Response:
    - 201: {"status": 201, "message": "Sync completed", "users_synced": int}
    - 503: {"status": 503, "message": "Google API not available"}
    - 500: {"status": 500, "message": error message}
    """
    database = request.view_args['database']
    
    if not GOOGLE_AVAILABLE:
        return jsonify(status=503, message="Google API not configured"), 503
    
    try:
        google_client = create_client_from_env()
        if not google_client:
            return jsonify(status=503, 
                         message="Google credentials not configured"), 503
        
        # Log sync start
        log_id = log_sync_start(database, 'full')
        
        # Fetch all users from Google
        users = google_client.list_all_users()
        
        # Sync users to database
        users_synced = 0
        for user in users:
            if sync_user_to_db(database, user):
                users_synced += 1
        
        # Log sync completion
        log_sync_complete(database, log_id, users_synced, 0)
        
        return jsonify(status=201,
                      message="Sync completed",
                      users_synced=users_synced), 201
                      
    except Exception as e:
        log_sync_failed(database, log_id, str(e))
        return jsonify(status=500, message=str(e)), 500


@APP.route("/api/<database>/google/sync/photos", methods=['POST'])
def sync_google_photos(database=None):
    """POST: /api/<database>/google/sync/photos.
    
    Sync all Google Workspace user photos to database.
    
    Response:
    - 201: {"status": 201, "message": "Photo sync completed", "photos_synced": int}
    - 503: {"status": 503, "message": "Google API not available"}
    - 500: {"status": 500, "message": error message}
    """
    database = request.view_args['database']
    
    if not GOOGLE_AVAILABLE:
        return jsonify(status=503, message="Google API not configured"), 503
    
    try:
        google_client = create_client_from_env()
        if not google_client:
            return jsonify(status=503,
                         message="Google credentials not configured"), 503
        
        # Log sync start
        log_id = log_sync_start(database, 'photo')
        
        # Get all user IDs from database
        sql = "SELECT id, primary_email FROM " + database + ".google_users"
        users = fetchall(sql)
        
        photos_synced = 0
        for user_row in users:
            user_id = user_row[0]
            email = user_row[1]
            
            # Fetch photo from Google
            photo_result = google_client.get_user_photo(email)
            if photo_result:
                photo_data, mime_type = photo_result
                if sync_photo_to_db(database, user_id, photo_data, mime_type):
                    photos_synced += 1
        
        # Log sync completion
        log_sync_complete(database, log_id, 0, photos_synced)
        
        return jsonify(status=201,
                      message="Photo sync completed",
                      photos_synced=photos_synced), 201
                      
    except Exception as e:
        log_sync_failed(database, log_id, str(e))
        return jsonify(status=500, message=str(e)), 500


@APP.route("/api/<database>/google/users", methods=['GET'])
def get_google_users(database=None):
    """GET: /api/<database>/google/users.
    
    Get all synced Google Workspace users from database.
    Query params: limit (optional)
    
    Response:
    - 200: [{user fields}, ...]
    - 404: {"status": 404, "message": "Not Found"}
    """
    database = request.view_args['database']
    limit = request.args.get("limit", None)
    
    sql = (
        "SELECT id, primary_email, given_name, family_name, external_id, "
        "department, org_description, suspended, is_admin, last_login_time, synced_at "
        "FROM " + database + ".google_users ORDER BY primary_email"
    )
    
    if limit:
        sql += " LIMIT " + limit
    
    rows = fetchall(sql)
    
    if rows:
        result = []
        for row in rows:
            result.append({
                "id": row[0],
                "primaryEmail": row[1],
                "givenName": row[2],
                "familyName": row[3],
                "externalId": row[4],
                "department": row[5],
                "orgDescription": row[6],
                "suspended": bool(row[7]),
                "isAdmin": bool(row[8]),
                "lastLoginTime": row[9].isoformat() if row[9] else None,
                "syncedAt": row[10].isoformat() if row[10] else None,
            })
        return jsonify(result), 200
    
    return jsonify(status=404, message="Not Found"), 404


@APP.route("/api/<database>/google/users/<userKey>", methods=['GET'])
def get_google_user(database=None, userKey=None):
    """GET: /api/<database>/google/users/<userKey>.
    
    Get specific synced Google user by email or ID.
    
    Response:
    - 200: {user fields}
    - 404: {"status": 404, "message": "Not Found"}
    """
    database = request.view_args['database']
    user_key = request.view_args['userKey']
    
    # Treat userKey strictly as external_id (Google userID)
    sql = (
        "SELECT id, primary_email, given_name, family_name, external_id, "
        "department, org_description, suspended, is_admin, last_login_time, synced_at "
        "FROM " + database + ".google_users "
        "WHERE external_id=%s LIMIT 1"
    )
    
    row = fetchone_params(sql, (user_key,))
    
    if row:
        return jsonify({
            "id": row[0],
            "primaryEmail": row[1],
            "givenName": row[2],
            "familyName": row[3],
            "externalId": row[4],
            "department": row[5],
            "orgDescription": row[6],
            "suspended": bool(row[7]),
            "isAdmin": bool(row[8]),
            "lastLoginTime": row[9].isoformat() if row[9] else None,
            "syncedAt": row[10].isoformat() if row[10] else None,
        }), 200
    
    return jsonify(status=404, message="Not Found"), 404


@APP.route("/api/<database>/google/users/<userKey>/photo", methods=['GET'])
def get_google_user_photo(database=None, userKey=None):
    """GET: /api/<database>/google/users/<userKey>/photo.
    
    Get synced Google user photo by email or ID.
    Returns either binary image (default) or JSON Data URI when requested.
    
    Query Parameters:
    - source=db|live   (default db) Fetch from DB cache or live Google API
    - datauri=true     Return JSON with {photoUrl: data:image/...}
    - format=datauri   Same as datauri=true
    - raw=1            Force binary response even if datauri requested
    
    Response (binary): 200 image bytes
    Response (JSON Data URI): {"photoUrl": "data:<mime>;base64,....", "mimeType": str, "externalId": str, "source": str}
    
    Response:
    - 200: Binary image data
    - 404: {"status": 404, "message": "Not Found"}
    """
    database = request.view_args['database']
    user_key = request.view_args['userKey']
    source = request.args.get('source', 'db').lower()
    want_data_uri = request.args.get('datauri', '').lower() in ['1', 'true', 'yes']
    if request.args.get('format', '').lower() == 'datauri':
        want_data_uri = True
    accept_header = request.headers.get('Accept', '')
    if 'application/json' in accept_header.lower():
        # Respect explicit JSON Accept preference
        want_data_uri = True
    force_raw = request.args.get('raw', '').lower() in ['1', 'true', 'yes'] or request.args.get('format', '').lower() == 'binary'
    
    # If source=live, fetch directly from Google Directory API via backend
    if source == 'live':
        if not GOOGLE_AVAILABLE:
            return jsonify(status=503, message="Google API not configured"), 503

        google_client = create_client_from_env()
        if not google_client:
            return jsonify(status=503, message="Google credentials not configured"), 503

        # Resolve primary email using external_id (userKey)
        sql_email = (
            "SELECT primary_email FROM " + database + ".google_users "
            "WHERE external_id=%s LIMIT 1"
        )
        email_row = fetchone_params(sql_email, (user_key,))
        if not email_row:
            return jsonify(status=404, message="User not found"), 404

        primary_email = email_row[0]
        # Also get internal numeric id for caching
        sql_id = (
            "SELECT id FROM " + database + ".google_users "
            "WHERE external_id=%s LIMIT 1"
        )
        id_row = fetchone_params(sql_id, (user_key,))
        try:
            photo_result = google_client.get_user_photo(primary_email)
            if photo_result:
                photo_data, mime_type = photo_result
                # Normalize to raw bytes
                if isinstance(photo_data, (bytes, bytearray)):
                    photo_bytes = bytes(photo_data)
                elif isinstance(photo_data, str):
                    # Attempt Base64 decode first
                    try:
                        padded = photo_data + '=' * ((4 - len(photo_data) % 4) % 4)
                        photo_bytes = base64.b64decode(padded, validate=False)
                    except Exception:
                        photo_bytes = photo_data.encode('utf-8', errors='ignore')
                else:
                    photo_bytes = bytes(str(photo_data), 'utf-8', errors='ignore')

                # Sniff mime if absent
                if not mime_type:
                    if len(photo_bytes) >= 2 and photo_bytes[0] == 0xFF and photo_bytes[1] == 0xD8:
                        mime_type = 'image/jpeg'
                    elif len(photo_bytes) >= 8 and photo_bytes[:8] == b'\x89PNG\r\n\x1a\n':
                        mime_type = 'image/png'
                    elif len(photo_bytes) >= 12 and photo_bytes[:4] == b'RIFF' and photo_bytes[8:12] == b'WEBP':
                        mime_type = 'image/webp'
                    else:
                        mime_type = 'application/octet-stream'

                # Cache live photo
                if id_row and id_row[0]:
                    try:
                        sync_photo_to_db(database, id_row[0], photo_bytes, mime_type)
                    except Exception:
                        pass

                # Decide representation
                if want_data_uri and not force_raw:
                    b64 = base64.b64encode(photo_bytes).decode('ascii')
                    data_uri = f"data:{mime_type};base64,{b64}"
                    return jsonify(photoUrl=data_uri,
                                   mimeType=mime_type,
                                   externalId=user_key,
                                   source='live'), 200
                # Binary fallback
                return send_file(BytesIO(photo_bytes),
                                 mimetype=mime_type or 'image/jpeg',
                                 as_attachment=False)
            return jsonify(status=404, message="Photo not found"), 404
        except Exception as e:
            return jsonify(status=500, message=str(e)), 500

    # Default: serve from synced database
    # Default DB fetch: resolve by external_id only
    sql_user = (
        "SELECT id FROM " + database + ".google_users "
        "WHERE external_id=%s LIMIT 1"
    )
    user_row = fetchone_params(sql_user, (user_key,))
    if not user_row:
        return jsonify(status=404, message="User not found"), 404

    user_id = user_row[0]
    sql_photo = (
        "SELECT photo_data, mime_type FROM " + database + ".google_user_photos "
        "WHERE user_id=%s LIMIT 1"
    )
    photo_row = fetchone_params(sql_photo, (user_id,))
    if photo_row and photo_row[0]:
        photo_data = photo_row[0]
        mime_type = photo_row[1] or 'image/jpeg'
        # Normalize
        try:
            if isinstance(photo_data, (bytes, bytearray)):
                photo_bytes = bytes(photo_data)
            elif isinstance(photo_data, str):
                try:
                    padded = photo_data + '=' * ((4 - len(photo_data) % 4) % 4)
                    photo_bytes = base64.b64decode(padded, validate=False)
                except Exception:
                    photo_bytes = photo_data.encode('utf-8', errors='ignore')
            else:
                photo_bytes = bytes(str(photo_data), 'utf-8', errors='ignore')
        except Exception:
            return jsonify(status=404, message="Photo decode failed"), 404

        if want_data_uri and not force_raw:
            b64 = base64.b64encode(photo_bytes).decode('ascii')
            data_uri = f"data:{mime_type};base64,{b64}"
            return jsonify(photoUrl=data_uri,
                           mimeType=mime_type,
                           externalId=user_key,
                           source='db'), 200

        return send_file(BytesIO(photo_bytes), mimetype=mime_type, as_attachment=False)

    return jsonify(status=404, message="Photo not found"), 404


@APP.route("/api/<database>/attendance/log", methods=['POST'])
def log_user_attendance(database=None):
    """POST: /api/<database>/attendance/log.

    Process kiosk RFID tap using attendance stored procedure.

    Request Body (JSON):
    {
        "rfidUID": "1111111111"
    }

    Response:
    - 201: {"status": 201, "message": "Attendance logged", ...tap payload}
    - 400: {"status": 400, "message": "Missing required fields"}
    - 500: {"status": 500, "message": error message}
    """
    database = request.view_args['database']
    
    if not request.is_json:
        return jsonify(status=400, message="Content-Type must be application/json"), 400

    data = request.get_json()

    rfid_uid = data.get('rfidUID') or data.get('rfid_uid')

    if not rfid_uid:
        return jsonify(status=400,
                      message="Missing required field: rfidUID"), 400

    if len(str(rfid_uid)) != 10 or not str(rfid_uid).isdigit():
        return jsonify(status=400,
                      message="rfidUID must be exactly 10 numeric digits"), 400
    
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True, dictionary=True)

        sql = "CALL " + database + ".sp_process_kiosk_tap(%s)"
        cur.execute(sql, (str(rfid_uid),))
        result = cur.fetchone()

        cur.close()
        cnx.close()

        if not result:
            return jsonify(status=500, message="No response from attendance procedure"), 500

        return jsonify(status=201,
                      message="Attendance logged",
                      attendance=result), 201

    except Exception as e:
        # Stored procedure raises SQLSTATE 45000 for invalid/deactivated RFID.
        if 'invalid or deactivated' in str(e).lower():
            return jsonify(status=400, message=str(e)), 400
        return jsonify(status=500, message=str(e)), 500


@APP.route("/api", methods=['POST'])
def post_api():
    """POST: /api."""
    if request.is_json:
        return jsonify(status=415, post='json'), 415

    if request.form:
        return jsonify(status=415, post='form'), 415

    if request.files:
        return jsonify(status=415, post='files'), 415

    if request.stream:

        if request.content_type == 'image/jpg':
            return jsonify(status=415, post='stream', content_type='image/jpg'), 415

        if request.content_type == 'application/octet-stream':
            return jsonify(status=415,
                           post='stream',
                           content_type='application/octet-stream'), 415

        if str(request.content_type).lower().startswith('text/plain'):
            return jsonify(status=415, post='stream', content_type='text/plain'), 415

        if str(request.content_type).lower().startswith('text/sql'):
            return post_sql()

        return jsonify(status=415, post='stream'), 415

    return jsonify(status=415,
                   error='Unsupported Media Type',
                   method='POST'), 415


@APP.route("/api/<database>/<table>", methods=['POST'])
def post_insert(database=None, table=None):
    """POST: /api/<database>/<table>."""
    # Create a new row. key1=val1,key2=val2.
    database = request.view_args['database']
    table = request.view_args['table']

    if request.is_json:
        return post_json(database, table)

    if request.form:
        return post_form(database, table)

    _return = {'status': 417,
               'message': 'Expectation Failed',
               'details': 'Can Not Meet Expectation: request-header field',
               'method': 'POST',
               'insert': False}
    return jsonify(_return), 417


@APP.route("/api/<database>/<table>/<key>", methods=['DELETE'])
def delete_one(database=None, table=None, key=None):
    """DELETE: /api/<database>/<table>:id."""
    # Delete a row by primary key id?column=
    database = request.view_args['database']
    table = request.view_args['table']
    key = request.view_args['key']

    column = request.args.get("column", 'id')

    sql = "DELETE FROM " + database + "." + table
    sql += " WHERE " + column + "='" + key + "'"

    delete = sqlcommit(sql)

    if delete > 0:
        return jsonify(status=211, message="Deleted", delete=True), 211

    return jsonify(status=466, message="Failed Delete", delete=False), 466


@APP.route("/api/<database>/<table>/<key>", methods=['PATCH'])
def patch_one(database=None, table=None, key=None):
    """PATCH: /api/<database>/<table>:id."""
    # Update row element by primary key (single key/val) id?column=
    database = request.view_args['database']
    table = request.view_args['table']
    key = request.view_args['key']

    column = request.args.get("column", 'id')

    if not request.headers['Content-Type'] == 'application/json':
        return jsonify(status=412, errorType="Precondition Failed"), 412

    post = request.get_json()

    if len(post) > 1:
        _return = {'status': 405,
                   'errorType': 'Method Not Allowed',
                   'errorMessage': 'Single Key-Value Only',
                   'update': False}
        return jsonify(_return), 405

    for _key in post:
        field = _key
        value = post[_key]

    sql = "UPDATE " + database + "." + table
    sql += " SET " + field + "='" + value + "' WHERE " + column + "='" + key + "'"

    update = sqlcommit(sql)

    if update > 0:
        return jsonify(status=201, message="Created", update=True), 201

    return jsonify(status=465, message="Failed Update", update=False), 465


@APP.route("/api/<database>/<table>", methods=['PUT'])
def put_replace(database=None, table=None):
    """PUT: /api/<database>/<table>."""
    # Replace existing row with new row. key1=val1,key2=val2."""
    database = request.view_args['database']
    table = request.view_args['table']

    if not request.headers['Content-Type'] == 'application/json':
        return jsonify(status=412, errorType="Precondition Failed"), 412

    post = request.get_json()

    placeholders = ['%s'] * len(post)

    fields = ",".join([str(key) for key in post])
    places = ",".join([str(key) for key in placeholders])

    records = []
    for key in post:
        records.append(post[key])

    sql = "REPLACE INTO " + database + "." + table
    sql += " (" + fields + ") VALUES (" + places + ")"

    replace = sqlexec(sql, records)

    if replace > 0:
        return jsonify(status=201,
                       message="Created",
                       replace=True,
                       rowid=replace), 201

    return jsonify(status=461, message="Failed Create", replace=False), 461


@APP.errorhandler(404)
def not_found(_e=None):
    """Not_Found: HTTP File Not Found 404."""
    message = {'status': 404, 'errorType': 'Not Found: ' + request.url}
    return jsonify(message), 404


@APP.errorhandler(Exception)
def handle_exception(_e):
    """Exception: HTTP Exception."""
    if isinstance(_e, HTTPException):
        return jsonify(status=_e.code,
                       errorType="HTTP Exception",
                       errorMessage=str(_e)), _e.code

    if type(_e).__name__ == 'OperationalError':
        return jsonify(status=512,
                       errorType="OperationalError",
                       errorMessage=str(_e)), 512

    if type(_e).__name__ == 'InterfaceError':
        return jsonify(status=512,
                       errorType="InterfaceError",
                       errorMessage=str(_e)), 512

    if type(_e).__name__ == 'ProgrammingError':
        return jsonify(status=512,
                       errorType="ProgrammingError",
                       errorMessage=str(_e)), 512

    if type(_e).__name__ == 'AttributeError':
        return jsonify(status=512,
                       errorType="AttributeError",
                       errorMessage=str(_e)), 512

    res = {'status': 500, 'errorType': 'Internal Server Error'}
    res['errorMessage'] = str(_e)
    return jsonify(res), 500


def post_sql():
    """post: sql."""
    post = request.data
    sql = post.decode('utf-8')

    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)

    try:
        for result in cur.execute(sql, multi=True):

            if result.with_rows:
                return jsonify(result.fetchall()), 200

            cnx.commit()
            return jsonify(status=201,
                           statment=result.statement,
                           rowcount=result.rowcount,
                           lastrowid=result.lastrowid), 201
    finally:
        cur.close()
        cnx.close()

    return jsonify(status=202, method='POST'), 202


def post_json(database, table):
    """post: json data application/json."""
    post = request.get_json()

    placeholders = ['%s'] * len(post)

    fields = ",".join([str(key) for key in post])
    places = ",".join([str(key) for key in placeholders])

    records = []
    for key in post:
        records.append(post[key])

    sql = "INSERT INTO " + database + "." + table
    sql += " (" + fields + ") VALUES (" + places + ")"

    insert = sqlexec(sql, records)

    if insert > 0:
        return jsonify(status=201,
                       message="Created",
                       insert=True,
                       rowid=insert), 201

    return jsonify(status=461, message="Failed Create", insert=False), 461


def post_form(database, table):
    """post: form data application/x-www-form-urlencoded."""
    credentials = request.form.get('credentials', None)

    if credentials:

        columns = []
        records = []
        for key in request.form.keys():
            if key == 'credentials':
                continue
            columns.append(key)
            records.append(request.form[key])

        count = len(request.form) - 1
        placeholders = ['%s'] * count

        places = ",".join([str(key) for key in placeholders])

        fields = ",".join([str(key) for key in columns])

        base64_user, base64_pass = base64_untoken(credentials.encode('ascii'))

        sql = "INSERT INTO " + database + "." + table
        sql += " (" + fields + ") VALUES (" + places + ")"

        insert = sqlinsert(sql, records, base64_user, base64_pass)

        if insert > 0:
            return jsonify(status=201,
                           message="Created",
                           method="POST",
                           insert=True,
                           rowid=insert), 201

        return jsonify(status=461,
                       message="Failed Create",
                       method="POST",
                       insert=False), 461

    return jsonify(status=401,
                   message='Unauthorized',
                   details='No valid authentication credentials for target resource',
                   method='POST',
                   insert=False), 401


def base64_untoken(base64_bytes):
    """base64: untoken."""
    token_bytes = base64.b64decode(base64_bytes)
    untoken = token_bytes.decode('ascii')
    base64_user = untoken.split(":", 1)[0]
    base64_pass = untoken.split(":", 1)[1]
    return base64_user, base64_pass


def fetchall(sql):
    """sql: fetchall."""
    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)
    cur.execute(sql)
    rows = cur.fetchall()
    cur.close()
    cnx.close()
    return rows


def fetchone(sql):
    """sql: fetchone."""
    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)
    cur.execute(sql)
    row = cur.fetchone()
    cur.close()
    cnx.close()
    return row


def fetchone_params(sql, params):
    """sql: fetchone with params."""
    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.close()
    cnx.close()
    return row


def sqlexec(sql, values):
    """sql: exec values."""
    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)
    cur.execute(sql, values)
    cnx.commit()
    lastrowid = cur.lastrowid
    cur.close()
    cnx.close()
    return lastrowid


def sqlcommit(sql):
    """sql: commit."""
    cnx = sql_connection()
    cur = cnx.cursor(buffered=True)
    cur.execute(sql)
    cnx.commit()
    rowcount = cur.rowcount
    cur.close()
    cnx.close()
    return rowcount


def sqlinsert(sql, values, user, password):
    """sql: insert values, user, password."""
    cnx = sql_connection(user, password)
    cur = cnx.cursor(buffered=True)
    cur.execute(sql, values)
    cnx.commit()
    lastrowid = cur.lastrowid
    cur.close()
    cnx.close()
    return lastrowid


def sql_connection(user=None, password=None):
    """sql: connection."""
    if not user:
        user = request.authorization.username

    if not password:
        password = request.authorization.password

    config = {
        'user':                   user,
        'password':               password,
        'host':                   request.headers.get('X-Host', '127.0.0.1'),
        'port':               int(request.headers.get('X-Port', '3306')),
        'database':               request.headers.get('X-Db', ''),
        'raise_on_warnings':      request.headers.get('X-Raise-Warnings', True),
        'get_warnings':           request.headers.get('X-Get-Warnings', True),
        'auth_plugin':            request.headers.get('X-Auth-Plugin', 'mysql_native_password'),
        'use_pure':               request.headers.get('X-Pure', True),
        'use_unicode':            request.headers.get('X-Unicode', True),
        'charset':                request.headers.get('X-Charset', 'utf8'),
        'connection_timeout': int(request.headers.get('X-Connection-Timeout', 10)),
    }
    _db = mysql.connector.connect(**config)
    return _db


def sync_user_to_db(database, user):
    """Sync Google user data to database.
    
    Args:
        database: Database name
        user: User dictionary from Google API
        
    Returns:
        Boolean indicating success
    """
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True)
        
        # Parse last login time
        last_login = None
        if user.get('lastLoginTime'):
            try:
                # Google format: 2023-11-27T10:30:00.000Z
                last_login = datetime.fromisoformat(
                    user['lastLoginTime'].replace('Z', '+00:00')
                )
            except (ValueError, AttributeError):
                pass
        
        sql = (
            "REPLACE INTO " + database + ".google_users "
            "(id, primary_email, given_name, family_name, external_id, "
            "department, org_description, suspended, is_admin, last_login_time) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        )
        
        values = (
            user.get('id'),
            user.get('primaryEmail'),
            user.get('givenName'),
            user.get('familyName'),
            user.get('externalId'),
            user.get('department'),
            user.get('orgDescription'),
            user.get('suspended', False),
            user.get('isAdmin', False),
            last_login
        )
        
        cur.execute(sql, values)
        cnx.commit()
        cur.close()
        cnx.close()
        return True
        
    except Exception as e:
        print(f"Error syncing user {user.get('primaryEmail')}: {e}")
        return False


def sync_photo_to_db(database, user_id, photo_data, mime_type):
    """Sync Google user photo to database.
    
    Args:
        database: Database name
        user_id: Google user ID
        photo_data: Binary photo data
        mime_type: Photo MIME type
        
    Returns:
        Boolean indicating success
    """
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True)
        
        sql = (
            "REPLACE INTO " + database + ".google_user_photos "
            "(user_id, photo_data, mime_type) VALUES (%s, %s, %s)"
        )
        
        cur.execute(sql, (user_id, photo_data, mime_type))
        cnx.commit()
        cur.close()
        cnx.close()
        return True
        
    except Exception as e:
        print(f"Error syncing photo for user {user_id}: {e}")
        return False


def log_sync_start(database, sync_type):
    """Log the start of a sync operation.
    
    Args:
        database: Database name
        sync_type: Type of sync ('full', 'user', 'photo')
        
    Returns:
        Log ID
    """
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True)
        
        sql = (
            "INSERT INTO " + database + ".google_sync_log "
            "(sync_type, sync_status) VALUES (%s, %s)"
        )
        
        cur.execute(sql, (sync_type, 'started'))
        cnx.commit()
        log_id = cur.lastrowid
        cur.close()
        cnx.close()
        return log_id
        
    except Exception as e:
        print(f"Error logging sync start: {e}")
        return None


def log_sync_complete(database, log_id, users_synced, photos_synced):
    """Log the completion of a sync operation.
    
    Args:
        database: Database name
        log_id: Log entry ID
        users_synced: Number of users synced
        photos_synced: Number of photos synced
    """
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True)
        
        sql = (
            "UPDATE " + database + ".google_sync_log "
            "SET sync_status=%s, users_synced=%s, photos_synced=%s, "
            "completed_at=NOW() WHERE id=%s"
        )
        
        cur.execute(sql, ('completed', users_synced, photos_synced, log_id))
        cnx.commit()
        cur.close()
        cnx.close()
        
    except Exception as e:
        print(f"Error logging sync completion: {e}")


def log_sync_failed(database, log_id, error_message):
    """Log a failed sync operation.
    
    Args:
        database: Database name
        log_id: Log entry ID
        error_message: Error message
    """
    try:
        cnx = sql_connection()
        cur = cnx.cursor(buffered=True)
        
        sql = (
            "UPDATE " + database + ".google_sync_log "
            "SET sync_status=%s, error_message=%s, completed_at=NOW() "
            "WHERE id=%s"
        )
        
        cur.execute(sql, ('failed', error_message, log_id))
        cnx.commit()
        cur.close()
        cnx.close()
        
    except Exception as e:
        print(f"Error logging sync failure: {e}")


def main():
    """main: app."""
    APP.run(port=8980, debug=False)


if __name__ == "__main__":
    main()
