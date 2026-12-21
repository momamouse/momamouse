#!/bin/bash

# Momamouse API Test Script
# This script demonstrates how to use the Momamouse API

# Configuration
API_KEY="change-this-default-api-key"
BASE_URL="http://localhost:5000/api"

echo "=========================================="
echo "Momamouse API Test Script"
echo "=========================================="
echo ""

# Test 1: Health Check (No Auth Required)
echo "1. Testing Health Check (Public Endpoint)..."
curl -s "${BASE_URL}/health" | python3 -m json.tool
echo ""
echo ""

# Test 2: Get Status (Auth Required)
echo "2. Testing Status Endpoint (Protected)..."
curl -s -H "X-API-Key: ${API_KEY}" "${BASE_URL}/status" | python3 -m json.tool
echo ""
echo ""

# Test 3: Get Next Scheduled Run
echo "3. Testing Next Scheduled Run..."
curl -s -H "X-API-Key: ${API_KEY}" "${BASE_URL}/next-scheduled-run" | python3 -m json.tool
echo ""
echo ""

# Test 4: Get History (Limited to 3 records)
echo "4. Testing History Endpoint (Limit: 3)..."
curl -s -H "X-API-Key: ${API_KEY}" "${BASE_URL}/history/3" | python3 -m json.tool
echo ""
echo ""

# Test 5: Get Account Stats
echo "5. Testing Account Stats..."
curl -s -H "X-API-Key: ${API_KEY}" "${BASE_URL}/account" | python3 -m json.tool | head -30
echo "   ... (truncated)"
echo ""
echo ""

# Test 6: Get Scheduler Status
echo "6. Testing Scheduler Status..."
curl -s -H "X-API-Key: ${API_KEY}" "${BASE_URL}/scheduler/status" | python3 -m json.tool
echo ""
echo ""

# Test 7: Test Without API Key (Should Fail)
echo "7. Testing Protected Endpoint Without API Key (Should Fail)..."
curl -s "${BASE_URL}/status" | python3 -m json.tool
echo ""
echo ""

# Test 8: Test With Invalid API Key (Should Fail)
echo "8. Testing With Invalid API Key (Should Fail)..."
curl -s -H "X-API-Key: invalid-key" "${BASE_URL}/status" | python3 -m json.tool
echo ""
echo ""

# Test 9: API Documentation
echo "9. Getting API Documentation..."
curl -s "${BASE_URL}/docs" | python3 -c "import json, sys; data = json.load(sys.stdin); print(json.dumps({'version': data['version'], 'endpoint_count': len(data['endpoints']['public']) + len(data['endpoints']['protected'])}, indent=2))"
echo ""
echo ""

echo "=========================================="
echo "All tests completed!"
echo "=========================================="
echo ""
echo "To trigger a manual ping, run:"
echo "  curl -X POST -H 'X-API-Key: ${API_KEY}' ${BASE_URL}/ping-now"
echo ""
echo "To export CSV data, run:"
echo "  curl -H 'X-API-Key: ${API_KEY}' ${BASE_URL}/export-as-csv > history.csv"
echo ""
