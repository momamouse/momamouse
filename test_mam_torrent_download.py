#!/usr/bin/env python3
"""
Test script to verify MAM torrent file download using existing authentication.
Tests the same authentication method that will be used in download_clients.py
"""

import sys
import requests
from settings import SettingsDB

def test_mam_torrent_download():
    """Test downloading a .torrent file from MAM using stored cookie"""
    
    print("=== MAM Torrent Download Test ===\n")
    
    # Get MAM cookie from settings
    settings = SettingsDB()
    app_settings = settings.get_settings("app")
    mam_id = app_settings.get("mam_id")
    
    if not mam_id:
        print("❌ ERROR: mam_id cookie not configured in settings")
        print("   Please configure your MAM ID in settings first")
        return False
    
    print(f"✓ Found MAM cookie: {mam_id[:20]}...")
    
    # Prompt for torrent download URL
    print("\nEnter a MAM torrent download URL to test:")
    print("(Example: https://www.myanonamouse.net/tor/download.php/...)")
    torrent_url = input("> ").strip()
    
    if not torrent_url.startswith("https://www.myanonamouse.net/tor/download.php/"):
        print("❌ ERROR: Invalid MAM download URL")
        return False
    
    print(f"\n✓ Testing download from: {torrent_url[:80]}...")
    
    try:
        # Create session with MAM cookie
        session = requests.Session()
        session.cookies.set('mam_id', mam_id, domain='.myanonamouse.net')
        
        print("✓ Created session with MAM authentication cookie")
        
        # Download torrent file
        print("⏳ Downloading .torrent file...")
        response = session.get(torrent_url, timeout=30)
        
        print(f"✓ HTTP Status: {response.status_code}")
        print(f"✓ Content-Type: {response.headers.get('Content-Type', 'not set')}")
        print(f"✓ Content-Length: {len(response.content)} bytes")
        
        # Check for authentication errors
        if response.status_code == 401:
            print("\n❌ FAILED: 401 Unauthorized")
            print("   Your mam_id cookie is invalid or expired")
            print("   Please reconnect to MAM in settings")
            return False
        
        if response.status_code != 200:
            print(f"\n❌ FAILED: HTTP {response.status_code}")
            print(f"   Response: {response.text[:200]}")
            return False
        
        # Validate it's a torrent file
        print("\n✓ Validating torrent file format...")
        
        # Check content type
        content_type = response.headers.get('Content-Type', '')
        if 'application/x-bittorrent' in content_type:
            print("✓ Content-Type is correct: application/x-bittorrent")
        else:
            print(f"⚠️  WARNING: Unexpected Content-Type: {content_type}")
        
        # Check file signature (torrent files start with 'd8:announce' or similar)
        if response.content.startswith(b'd'):
            print("✓ File signature is valid (bencode format)")
        else:
            print(f"❌ FAILED: Invalid file signature")
            print(f"   First 50 bytes: {response.content[:50]}")
            return False
        
        # Try to decode as bencode to verify structure
        try:
            import bencodepy
            torrent_data = bencodepy.decode(response.content)
            print("✓ Successfully decoded torrent file (valid bencode)")
            
            # Show some torrent info
            if b'info' in torrent_data:
                info = torrent_data[b'info']
                if b'name' in info:
                    name = info[b'name'].decode('utf-8', errors='ignore')
                    print(f"✓ Torrent name: {name}")
        except ImportError:
            print("⚠️  bencodepy not installed, skipping structure validation")
            print("   (pip install bencodepy to enable)")
        except Exception as e:
            print(f"⚠️  Could not decode torrent structure: {e}")
        
        print("\n" + "="*50)
        print("✅ SUCCESS: Torrent file downloaded successfully!")
        print("="*50)
        print(f"\nFile size: {len(response.content)} bytes")
        print("Authentication method works correctly.")
        print("Ready to integrate into download_clients.py")
        
        return True
        
    except requests.exceptions.Timeout:
        print("\n❌ FAILED: Connection timeout")
        print("   MAM did not respond within 30 seconds")
        return False
    except requests.exceptions.RequestException as e:
        print(f"\n❌ FAILED: Network error")
        print(f"   {str(e)}")
        return False
    except Exception as e:
        print(f"\n❌ FAILED: Unexpected error")
        print(f"   {str(e)}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    success = test_mam_torrent_download()
    sys.exit(0 if success else 1)
