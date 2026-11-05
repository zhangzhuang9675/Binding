import http.client,json,tempfile,threading,unittest
from film_share.web_server import create_server
class FollowupHttp(unittest.TestCase):
    def test_auth_csrf_and_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            server=create_server(port=0,data_dir=directory)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            connection=http.client.HTTPConnection('localhost',server.server_port,timeout=10)
            origin='http://localhost:'+str(server.server_port)
            try:
                connection.request('GET','/api/followups');response=connection.getresponse();self.assertEqual(response.status,401);response.read()
                body=json.dumps({'password':'http-fixture-password'})
                connection.request('POST','/api/setup',body,{'Origin':origin,'Content-Type':'application/json'})
                response=connection.getresponse();cookie=response.getheader('Set-Cookie').split(';')[0];session=json.loads(response.read())
                connection.request('GET','/api/followups',headers={'Cookie':cookie});response=connection.getresponse();self.assertEqual(response.status,200);self.assertEqual(json.loads(response.read())['active'],[])
                connection.request('POST','/api/followups/check',json.dumps({'id':1}),{'Origin':origin,'Cookie':cookie,'Content-Type':'application/json'})
                response=connection.getresponse();self.assertEqual(response.status,403);response.read()
                connection.request('POST','/api/followups/check',json.dumps({'id':1}),{'Origin':origin,'Cookie':cookie,'Content-Type':'application/json','X-CSRF-Token':session['csrf']})
                response=connection.getresponse();self.assertEqual(response.status,400);self.assertIn('error',json.loads(response.read()))
            finally:
                connection.close();server.shutdown();server.server_close();thread.join(2)
if __name__=='__main__':unittest.main()
