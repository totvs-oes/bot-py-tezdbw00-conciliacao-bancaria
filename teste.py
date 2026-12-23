

def main():
    lista = [1,4677,54,5,8,854,4]
    pares = []
    impares = []

    for i in lista:
        if i % 2 == 0:
            pares.append(i)
        else:
            impares.append(i)

    print(pares)
    print(impares)


if __name__ == '__main__':
    main()