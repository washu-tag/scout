import HomeClient from './HomeClient';
import { requestModel } from '@/lib/catalog/request';
import { productName, showDeveloperCredit } from '@/lib/site';

// Force dynamic rendering: the catalog, the session, and the request host are
// all read at request time.
export const dynamic = 'force-dynamic';

export default async function Home() {
  return (
    <HomeClient
      model={await requestModel()}
      productName={productName()}
      environment={process.env.SCOUT_ENV ?? 'local'}
      siteName={process.env.SCOUT_ENV || productName()}
      showDeveloperCredit={showDeveloperCredit()}
      deployerName={process.env.DEPLOYER_NAME}
    />
  );
}
