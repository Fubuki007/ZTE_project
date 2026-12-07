function [Q,R,order] = fixed_qr(A,bits,tolerance)
% 带列主元的修正 Gram–Schmidt，乘加、基向量和剩余列逐步量化。
cols = size(A,2);
Q = zeros(size(A),'like',A);
R = zeros(cols,'like',A);
order = 1:cols;
rankA = 0;
for j = 1:cols
    remaining = j:cols;
    [magnitude,which] = max(vecnorm(A(:,remaining)));
    if magnitude <= tolerance
        break;
    end
    pivot = remaining(which);
    A(:,[j pivot]) = A(:,[pivot j]);
    R(:,[j pivot]) = R(:,[pivot j]);
    order([j pivot]) = order([pivot j]);
    Q(:,j) = fixed_quantize(A(:,j)/magnitude,bits);
    R(j,j) = magnitude;
    if j < cols
        R(j,j+1:end) = fixed_quantize(fixed_matmul(Q(:,j)',A(:,j+1:end),bits),bits);
        A(:,j+1:end) = fixed_quantize(A(:,j+1:end)-Q(:,j)*R(j,j+1:end),bits);
    end
    rankA = j;
end
Q = Q(:,1:rankA);
R = R(1:rankA,1:rankA);
end
