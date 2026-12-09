import time
import email
import imaplib
import re
from tools.apply_agent.fetch_verification_code import load_credentials, decode_header_str, extract_body

def fetch_fresh_otp(start_ts=None, prev_code=None, timeout=60):
    user, pw = load_credentials()
    mail = imaplib.IMAP4_SSL('imap.gmail.com')
    mail.login(user, pw)
    mail.select('"[Gmail]/All Mail"', readonly=True)
    start = time.time()
    
    while time.time() - start < timeout:
        status, data = mail.search(None, 'ALL')
        if data and data[0]:
            ids = data[0].split()
            for mid in reversed(ids[-5:]):
                _, msg_data = mail.fetch(mid, '(RFC822)')
                msg = email.message_from_bytes(msg_data[0][1])
                subj = decode_header_str(msg.get('Subject', ''))
                frm = decode_header_str(msg.get('From', ''))
                if 'Serviceo' in subj or 'stytch' in frm or 'login code' in subj.lower():
                    body = extract_body(msg)
                    m = re.search(r'\b([0-9]{6})\b', body)
                    if m:
                        code = m.group(1)
                        if prev_code and code == prev_code:
                            continue
                        print(f"fetch_fresh_otp found NEW code: {code} from subject: {subj}")
                        return code
        time.sleep(2)
    return None
