docker compose up -d --build
docker compose ps
Start-Sleep -Seconds 3
curl.exe -s http://localhost:8000/api/v1/health/ready