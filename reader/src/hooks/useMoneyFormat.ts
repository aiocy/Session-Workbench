export const useMoneyFormat = () => ({
  money:(x:number)=>"$"+x.toFixed(2),
  moneyCompact:(x:number)=>"$"+x.toPrecision(2),
});
