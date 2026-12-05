import requests
import json


class MyRainDancer:
    def __init__(self, client='', username='', password=''):  # nosec B107
        """Creates a Raindancer object with auth

        Parameters
        ----------
        client: str
        username: str
        password: str
        """
        self.auth = "client={}&username={}&password={}".format(client, username, password)
        self.operations = None

    def get_operation_data(self):
        """Collects data from crops returns a list of list with guid and
        names for the crops

        Returns
        -------
        dict
        or str = Failed
        """
        self.operations = requests.get("https://portal.myraindancer.com/api/v1/operations?" + self.auth, timeout=30)
        test = json.loads(self.operations.text)
        try:
            data = test['data']
            return data
        except KeyError:
            return 'Failed'
