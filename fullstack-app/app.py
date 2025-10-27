from flask import Flask, request, jsonify
import psycopg2
from psycopg2.extras import RealDictCursor
import redis
import os
import json
import time

app = Flask(__name__)

# Configuration from environment variables
DB_HOST = os.getenv('DB_HOST', 'db')
DB_NAME = os.getenv('DB_NAME', 'users_db')
DB_USER = os.getenv('DB_USER', 'postgres')
DB_PASSWORD = os.getenv('DB_PASSWORD', 'postgres')
REDIS_HOST = os.getenv('REDIS_HOST', 'cache')
REDIS_PORT = int(os.getenv('REDIS_PORT', 6379))

# Initialize Redis connection
redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)

def get_db_connection():
    """Create a database connection with retry logic"""
    max_retries = 5
    for i in range(max_retries):
        try:
            conn = psycopg2.connect(
                host=DB_HOST,
                database=DB_NAME,
                user=DB_USER,
                password=DB_PASSWORD,
                cursor_factory=RealDictCursor
            )
            return conn
        except psycopg2.OperationalError as e:
            if i < max_retries - 1:
                print(f"Database connection attempt {i+1} failed, retrying...")
                time.sleep(2)
            else:
                raise e

def init_db():
    """Initialize database schema"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) UNIQUE NOT NULL,
            age INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    cur.close()
    conn.close()
    print("✅ Database initialized successfully")

# Initialize database on startup
try:
    init_db()
except Exception as e:
    print(f"⚠️  Database initialization failed: {e}")

@app.route('/')
def home():
    """Home endpoint with API documentation"""
    return jsonify({
        'message': 'Bienvenue sur l\'API Flask avec PostgreSQL et Redis!',
        'welcome': 'Welcome to the Flask API with PostgreSQL and Redis!',
        'endpoints': {
            'POST /users': 'Créer un utilisateur / Create a user',
            'GET /users': 'Lister les utilisateurs / List all users',
            'GET /users/<id>': 'Récupérer un utilisateur / Get a user',
            'PUT /users/<id>': 'Modifier un utilisateur / Update a user',
            'DELETE /users/<id>': 'Supprimer un utilisateur / Delete a user',
            'GET /health': 'Health check endpoint'
        }
    })

@app.route('/health')
def health():
    """Health check endpoint"""
    try:
        # Check database connection
        conn = get_db_connection()
        conn.close()
        db_status = 'healthy'
    except Exception as e:
        db_status = f'unhealthy: {str(e)}'
    
    try:
        # Check Redis connection
        redis_client.ping()
        redis_status = 'healthy'
    except Exception as e:
        redis_status = f'unhealthy: {str(e)}'
    
    status_code = 200 if db_status == 'healthy' and redis_status == 'healthy' else 503
    
    return jsonify({
        'status': 'healthy' if status_code == 200 else 'unhealthy',
        'database': db_status,
        'redis': redis_status
    }), status_code

@app.route('/users', methods=['POST'])
def create_user():
    """Create a new user"""
    data = request.get_json()
    
    if not data or 'name' not in data or 'email' not in data:
        return jsonify({'error': 'Name and email are required'}), 400
    
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            'INSERT INTO users (name, email, age) VALUES (%s, %s, %s) RETURNING *',
            (data['name'], data['email'], data.get('age'))
        )
        user = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()
        
        # Invalidate cache
        redis_client.delete('users_list')
        
        return jsonify({
            'message': 'User created successfully',
            'user': dict(user)
        }), 201
    except psycopg2.IntegrityError:
        return jsonify({'error': 'Email already exists'}), 409
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/users', methods=['GET'])
def get_users():
    """Get all users (with Redis caching)"""
    # Check cache first
    cached_users = redis_client.get('users_list')
    if cached_users:
        return jsonify({
            'users': json.loads(cached_users),
            'source': 'cache'
        })
    
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT * FROM users ORDER BY id')
        users = cur.fetchall()
        cur.close()
        conn.close()
        
        # Convert to list of dicts
        users_list = [dict(user) for user in users]
        
        # Cache the result for 60 seconds
        redis_client.setex('users_list', 60, json.dumps(users_list, default=str))
        
        return jsonify({
            'users': users_list,
            'source': 'database'
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/users/<int:user_id>', methods=['GET'])
def get_user(user_id):
    """Get a specific user by ID"""
    # Check cache
    cache_key = f'user_{user_id}'
    cached_user = redis_client.get(cache_key)
    if cached_user:
        return jsonify({
            'user': json.loads(cached_user),
            'source': 'cache'
        })
    
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT * FROM users WHERE id = %s', (user_id,))
        user = cur.fetchone()
        cur.close()
        conn.close()
        
        if user is None:
            return jsonify({'error': 'User not found'}), 404
        
        user_dict = dict(user)
        
        # Cache for 60 seconds
        redis_client.setex(cache_key, 60, json.dumps(user_dict, default=str))
        
        return jsonify({
            'user': user_dict,
            'source': 'database'
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/users/<int:user_id>', methods=['PUT'])
def update_user(user_id):
    """Update a user"""
    data = request.get_json()
    
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        
        # Build dynamic update query
        update_fields = []
        update_values = []
        
        if 'name' in data:
            update_fields.append('name = %s')
            update_values.append(data['name'])
        if 'email' in data:
            update_fields.append('email = %s')
            update_values.append(data['email'])
        if 'age' in data:
            update_fields.append('age = %s')
            update_values.append(data['age'])
        
        if not update_fields:
            return jsonify({'error': 'No valid fields to update'}), 400
        
        update_values.append(user_id)
        query = f"UPDATE users SET {', '.join(update_fields)} WHERE id = %s RETURNING *"
        
        cur.execute(query, update_values)
        user = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()
        
        if user is None:
            return jsonify({'error': 'User not found'}), 404
        
        # Invalidate cache
        redis_client.delete(f'user_{user_id}')
        redis_client.delete('users_list')
        
        return jsonify({
            'message': 'User updated successfully',
            'user': dict(user)
        })
    except psycopg2.IntegrityError:
        return jsonify({'error': 'Email already exists'}), 409
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/users/<int:user_id>', methods=['DELETE'])
def delete_user(user_id):
    """Delete a user"""
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('DELETE FROM users WHERE id = %s RETURNING id', (user_id,))
        deleted = cur.fetchone()
        conn.commit()
        cur.close()
        conn.close()
        
        if deleted is None:
            return jsonify({'error': 'User not found'}), 404
        
        # Invalidate cache
        redis_client.delete(f'user_{user_id}')
        redis_client.delete('users_list')
        
        return jsonify({
            'message': 'User deleted successfully',
            'id': deleted['id']
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
