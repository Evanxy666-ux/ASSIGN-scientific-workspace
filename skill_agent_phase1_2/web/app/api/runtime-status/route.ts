export function GET() {
  return Response.json({status:'RETIRED',health:'/api/v1/health/local-review'},{status:410});
}
