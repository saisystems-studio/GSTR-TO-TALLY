// The one current Connector installer. Change the version only together with uploading that installer to CONNECTOR_URL
// (check: python deploy/verify_live.py <site> <sha256 of the installer>).
export const CONNECTOR_VERSION = '1.3.3'
// Served path, unchanged: Nginx, deployed Connectors' links and verify_live.py use it.
export const CONNECTOR_URL = '/gstr2tally/downloads/GSTR2TallyConnectorSetup.exe'
// Name the customer's browser saves the file under.
export const CONNECTOR_FILE_NAME = 'GSTR2Tally_Connector_Setup.exe'
