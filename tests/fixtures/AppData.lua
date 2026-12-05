select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY_SCAN_STAT","Test-Horde",[[return {downloadTime=20,fields={"itemString","marketValue"},data={{6217,19},{"i:6217::i1",34}}}]])
select(2, ...).LoadData("AUCTIONDB_REGION_SALE","Test-US",[[return {downloadTime=12,fields={"itemString","regionSale","regionSoldPerDay","regionSalePercent"},data={{6217,16,VEG,7K}}}]])
select(2, ...).LoadData("AUCTIONDB_COMMODITY_HISTORICAL","Test-US",[[return {downloadTime=10,fields={"itemString","historical"},data={}}]])
select(2, ...).LoadData("APP_INFO","Global",[[return {version="1",lastSync=99}]])
