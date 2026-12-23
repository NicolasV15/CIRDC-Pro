"""Persistent reader cookies and server expiry must agree and preserve revocation."""
import hashlib
import time
from http.cookies import SimpleCookie

import pytest
from starlette.testclient import TestClient

from siftra.web.app import create_app
from siftra.web.auth import Accounts, READER_SESSION_SECONDS
from test_web import website as website  # noqa: F401


PASSWORD = 'fixture-persistent-password'


def sign_in(client, route='login', name='persistent'):
    csrf = client.get('/api/auth/session?prepare=1').json()['csrf']
    return client.post('/api/auth/' + route, json={'username': name, 'password': PASSWORD},
                       headers={'Origin': str(client.base_url).rstrip('/'), 'X-CSRF-Token': csrf})


def expires(accounts, token, value=None):
    digest = hashlib.sha256(token.encode()).hexdigest()
    with accounts.db() as db:
        if value is not None:
            db.execute('UPDATE sessions SET expires=? WHERE token_hash=?', (value, digest))
        row = db.execute('SELECT expires FROM sessions WHERE token_hash=?', (digest,)).fetchone()
        return row['expires'] if row else None


@pytest.mark.parametrize('route', ['login', 'register'])
def test_reader_cookie_and_database_keep_thirty_days_across_application_restart(website, route):
    app = create_app(website, reader_auth='public')
    if route == 'login':
        app.state.accounts.register('persistent', PASSWORD, 'fixture')
    with TestClient(app) as client:
        before = time.time()
        result = sign_in(client, route)
        assert result.status_code == 200
        header = next(h for h in result.headers.get_list('set-cookie') if h.startswith('siftra_reader='))
        cookie = SimpleCookie(header)['siftra_reader']
        assert int(cookie['max-age']) == READER_SESSION_SECONDS
        assert cookie['httponly'] and cookie['samesite'] == 'strict' and cookie['path'] == '/'
        token = client.cookies.get('siftra_reader')
        assert before + READER_SESSION_SECONDS <= expires(app.state.accounts, token) <= time.time() + READER_SESSION_SECONDS
    # A fresh app and client resolve the same persistent store, rather than process memory.
    with TestClient(create_app(website, reader_auth='public')) as reopened:
        reopened.cookies.set('siftra_reader', token)
        assert reopened.get('/api/auth/session').json()['user']['username'] == 'persistent'


@pytest.mark.parametrize('remaining', [3600, 29 * 86400 - 1])
def test_reader_renewal_extends_database_and_cookie_at_most_daily(website, remaining):
    app = create_app(website, reader_auth='public')
    with TestClient(app) as client:
        assert sign_in(client, 'register').status_code == 200
        token = client.cookies.get('siftra_reader')
        first = expires(app.state.accounts, token)
        assert 'set-cookie' not in client.get('/api/auth/session').headers
        assert expires(app.state.accounts, token) == first
        # A still-valid old eight-hour session is upgraded on the next visit as well.
        expires(app.state.accounts, token, time.time() + remaining)
        before = time.time()
        renewed = client.get('/api/auth/session')
        assert renewed.json()['user']['username'] == 'persistent'
        assert 'Max-Age=2592000' in renewed.headers['set-cookie']
        assert expires(app.state.accounts, token) >= before + READER_SESSION_SECONDS
        assert client.cookies.get('siftra_reader') == token
        assert 'set-cookie' not in client.get('/api/auth/session').headers


@pytest.mark.parametrize('revoke', ['expired', 'logout', 'password', 'disabled'])
def test_returning_reader_cannot_renew_expired_or_revoked_session(website, revoke):
    app = create_app(website, reader_auth='public')
    with TestClient(app) as client:
        result = sign_in(client, 'register')
        token = client.cookies.get('siftra_reader')
        expires(app.state.accounts, token, time.time() + 3600)
        if revoke == 'expired':
            expires(app.state.accounts, token, time.time() - 1)
        elif revoke == 'logout':
            result = client.post('/api/auth/logout', headers={
                'Origin': 'http://testserver', 'X-CSRF-Token': result.json()['csrf']})
            assert result.status_code == 200 and 'Max-Age=0' in result.headers['set-cookie']
        elif revoke == 'password':
            app.state.accounts.change('persistent', PASSWORD, 'fixture-replacement-password')
        else:
            app.state.accounts.disable('persistent', False, 'fixture-admin')
        client.cookies.clear()
        client.cookies.set('siftra_reader', token)
        assert app.state.accounts.renew(token, 'reader') is False
        response = client.get('/api/auth/session')
        assert response.json()['user'] is None and 'set-cookie' not in response.headers
        assert client.get('/api/me/settings').status_code == 401


def test_administrator_session_stays_one_hour_and_never_renews(website):
    app = create_app(website, 'admin')
    app.state.accounts.create('persistent', PASSWORD, 'admin')
    app.state.accounts.reset('persistent', PASSWORD, must_change=False)
    with TestClient(app, base_url='http://127.0.0.1:18089') as client:
        result = sign_in(client)
        assert result.status_code == 200
        assert 'Max-Age=3600' in result.headers['set-cookie']
        token = client.cookies.get('siftra_admin')
        expiry = expires(app.state.accounts, token)
        assert time.time() + 3590 < expiry <= time.time() + 3600
        assert 'set-cookie' not in client.get('/api/auth/session').headers
        assert expires(app.state.accounts, token) == expiry
        assert Accounts().session(token, 'reader') is None


def test_initial_password_session_is_not_silently_renewed(website):
    accounts = Accounts()
    accounts.create('persistent', PASSWORD)
    token, _ = accounts.login('persistent', PASSWORD, 'reader', 'fixture')
    expiry = expires(accounts, token, time.time() + 3600)
    assert accounts.renew(token, 'reader') is False
    assert expires(accounts, token) == expiry
