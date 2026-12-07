function x = fixed_tri_solve(R,b,bits)
% 回代，每个残差和除法结果按本列数值范围量化。
x = zeros(size(b),'like',b);
for row = size(R,1):-1:1
    tail = row+1:size(R,1);
    residual = b(row,:);
    if ~isempty(tail)
        residual = residual - fixed_matmul(R(row,tail),x(tail,:),bits);
    end
    x(row,:) = fixed_quantize(residual/R(row,row),bits);
end
end
